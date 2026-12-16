#!/usr/bin/env bash
# Phase-2 Step B/C: on the k3s 'clab' cluster, install Istio (with the SAME JSON access-logging
# meshConfig the L7 detector depends on), deploy the Online Boutique app spread across the two
# worker nodes, and expose the ingress on the gateway node via NodePort (k3s has no cloud LB).
#
# Run from ai-model/vm/ AFTER phase2_up.sh shows 3 Ready nodes. Uses the fetched kubeconfig.
#   ./deploy_istio_app.sh                 # full app
#   ./deploy_istio_app.sh --trim          # scale down the checkout-flow services to save RAM
#   KUBECONFIG=... ./deploy_istio_app.sh  # override kubeconfig path
#
# Reuses repo configs: ../../istio-logging.yaml, ../../telemetry.yaml,
# ../../istio-manifests/{frontend-gateway,frontend}.yaml, ../../release/kubernetes-manifests.yaml
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"              # repo root (ai-model/vm -> repo)
NS=default
TRIM=0
GATEWAY_NODE=clab-gateway
export KUBECONFIG="${KUBECONFIG:-$HERE/clab-kubeconfig.yaml}"

for arg in "$@"; do
    case "$arg" in
        --trim) TRIM=1 ;;
        -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
        *) echo "unknown arg: $arg" >&2; exit 2 ;;
    esac
done

# --- locate istioctl (same logic as 00_setup_istio.sh) ----------------------------
ISTIOCTL="${ISTIOCTL:-}"
[[ -z "$ISTIOCTL" ]] && ISTIOCTL="$(command -v istioctl 2>/dev/null || ls -d "$HOME"/istio-*/bin/istioctl 2>/dev/null | sort -V | tail -1 || true)"
[[ -n "$ISTIOCTL" ]] || { echo "ERROR: istioctl not found (set ISTIOCTL=...)." >&2; exit 1; }
echo "using istioctl: $ISTIOCTL  | kubeconfig: $KUBECONFIG"

[[ -f "$KUBECONFIG" ]] || { echo "ERROR: kubeconfig $KUBECONFIG missing (run phase2_up.sh first)." >&2; exit 1; }
kubectl get nodes >/dev/null 2>&1 || { echo "ERROR: cluster unreachable via $KUBECONFIG." >&2; exit 1; }
ready=$(kubectl get nodes --no-headers 2>/dev/null | grep -c ' Ready ' || true)
echo "==> cluster nodes Ready: $ready"; kubectl get nodes -o wide

# --- 0. keep app pods off the gateway node; it only fronts traffic ----------------
echo "==> tainting $GATEWAY_NODE so app pods land on the workers"
kubectl taint node "$GATEWAY_NODE" workload=gateway:NoSchedule --overwrite

# --- 1. install Istio with the access-log meshConfig ------------------------------
echo "==> installing Istio (default profile + JSON access logging)"
"$ISTIOCTL" install -f "$ROOT/istio-logging.yaml" -y

# ingress gateway: NodePort (no cloud LB on k3s) + pin to the gateway node (tolerate its taint).
# externalTrafficPolicy=Local preserves the REAL client source IP (no SNAT) so the L7 view's
# downstream_remote_addr matches the L3/4 view's source IP -> the (client,window) fusion can align
# the two views. Requires hitting the ingress on the gateway node (10.10.0.10:<nodeport>), where the
# ingress pod is pinned. (Without Local, kube-proxy SNATs to a 10.42.x.x pod-net IP and the views
# never share a client key, so L7 can never contribute to the attacker's fused score.)
echo "==> ingress gateway -> NodePort + externalTrafficPolicy=Local, pinned to $GATEWAY_NODE"
kubectl -n istio-system patch svc istio-ingressgateway --type=merge \
    -p '{"spec":{"type":"NodePort","externalTrafficPolicy":"Local"}}'
for d in istiod istio-ingressgateway; do
    kubectl -n istio-system patch deploy "$d" --type=merge -p \
      '{"spec":{"template":{"spec":{"nodeSelector":{"role":"gateway"},"tolerations":[{"key":"workload","operator":"Equal","value":"gateway","effect":"NoSchedule"}]}}}}'
done
kubectl -n istio-system rollout status deploy/istiod --timeout=240s
kubectl -n istio-system rollout status deploy/istio-ingressgateway --timeout=240s

# --- 2. namespace injection + mesh-wide access-log Telemetry ----------------------
kubectl label namespace "$NS" istio-injection=enabled --overwrite
kubectl apply -f "$ROOT/telemetry.yaml"

# --- 3. deploy the app (sidecars inject because the ns is labeled first) -----------
echo "==> deploying Online Boutique (spread across the 2 worker nodes)"
kubectl apply -n "$NS" -f "$ROOT/release/kubernetes-manifests.yaml"

if [[ "$TRIM" == "1" ]]; then
    echo "==> --trim: scaling down checkout-flow services (homepage/cart stay up)"
    for d in checkoutservice paymentservice shippingservice emailservice; do
        kubectl -n "$NS" scale deploy "$d" --replicas=0 2>/dev/null || true
    done
fi

# --- 4. ingress Gateway + VirtualServices -----------------------------------------
kubectl apply -n "$NS" -f "$ROOT/istio-manifests/frontend-gateway.yaml"
kubectl apply -n "$NS" -f "$ROOT/istio-manifests/frontend.yaml"

echo "==> waiting for the app to settle (frontend)"
kubectl -n "$NS" rollout status deploy/frontend --timeout=300s || true

# --- 5. report placement + ingress URL --------------------------------------------
echo; echo "==> pod placement (app should be on clab-node1 / clab-node2):"
kubectl -n "$NS" get pods -o wide --no-headers | awk '{printf "    %-34s %-22s %s\n",$1,$7,$3}'
NP=$(kubectl -n istio-system get svc istio-ingressgateway -o jsonpath='{.spec.ports[?(@.name=="http2")].nodePort}' 2>/dev/null)
echo; echo "Ingress: http://10.10.0.10:${NP:-<nodeport>}/   (gateway node)"
echo "From the attacker VM:  ssh ubuntu@10.10.0.50 'curl -s -o /dev/null -w \"%{http_code}\\n\" http://10.10.0.10:${NP:-NODEPORT}/'"
echo "Next: wire the host detector (capture_from_cluster.sh) + retarget the attacks at 10.10.0.10:${NP:-NODEPORT}."

#!/usr/bin/env bash
# Bring up the WHOLE stack in one command, with the live GAT detector deployed alongside the cluster:
#   minikube  ->  Istio + JSON access logging + ingress gateway  ->  Online Boutique (skaffold)  ->  gat-detector
#
# After this, the trained model (ai-model/model.pt) is running inside the cluster (Deployment
# gat-detector in kube-system), capturing node traffic and scoring it live. Attack the cluster from the
# Kali VM (vm/provision_kali_vm.sh + ./09_attack_from_vm.sh) and watch it fire.
#
# Usage:
#   ./deploy_all.sh                 # start minikube (if down), istio, app, detector; wait until all Ready
#   ./deploy_all.sh --cpus 4 --memory 4096 --disk 32g
#   ./deploy_all.sh --down          # remove ONLY the detector (leaves the app + cluster running)
#
# Prereqs: minikube, skaffold, istioctl, docker; a trained ai-model/model.pt; the flowtools:local image
# (built on demand by 08_deploy_detector.sh). See docs/build_dataset/vm-attacker.md.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"

# kubectl shim: scripts can't use the interactive `minikube kubectl` alias.
if command -v kubectl >/dev/null 2>&1; then KUBECTL="kubectl"; else KUBECTL="minikube kubectl --"; fi
kc() { $KUBECTL "$@"; }

CPUS=4; MEM=4096; DISK=32g; ACTION=up
while [[ $# -gt 0 ]]; do
    case "$1" in
        --down) ACTION=down; shift ;;
        --cpus) CPUS="$2"; shift 2 ;;
        --memory) MEM="$2"; shift 2 ;;
        --disk) DISK="$2"; shift 2 ;;
        -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
done

if [[ "$ACTION" == "down" ]]; then
    echo "==> removing the detector (app + cluster left running)"
    "$HERE/08_deploy_detector.sh" down
    echo "done. (to stop everything: minikube stop)"
    exit 0
fi

# ---- 0. guard: model must exist (detector image bakes it in) --------------------
[[ -f "$HERE/model.pt" ]] || { echo "ERROR: $HERE/model.pt missing. Train + save it first:" >&2
    echo "  ./.venv/bin/python two_view_hetero_gat.py ... --views both --save model.pt" >&2; exit 1; }

# ---- 1. minikube up -------------------------------------------------------------
if minikube status 2>/dev/null | grep -q 'host: Running'; then
    echo "==> minikube already running"
else
    echo "==> starting minikube (docker driver, ${CPUS} cpus / ${MEM}MB / ${DISK})"
    minikube start --cpus="$CPUS" --memory "$MEM" --disk-size "$DISK"
fi
NODE_IP="$(minikube ip)"
echo "    node: $NODE_IP"

# ---- 2. Istio + logging + ingress gateway (idempotent) --------------------------
echo "==> Istio + access logging + ingress gateway"
"$HERE/00_setup_istio.sh"

# ---- 3. the app (Online Boutique) -----------------------------------------------
echo "==> deploying the app (skaffold run)"
( cd "$ROOT" && skaffold run )

# If the app pods predate the Istio namespace label, they won't have a sidecar -> roll them once.
fe="$(kc -n default get pod -l app=frontend -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
if [[ -n "$fe" ]] && ! kc -n default get pod "$fe" -o jsonpath='{.spec.containers[*].name}' | grep -qw istio-proxy; then
    echo "==> app pods have no sidecar; rolling them to inject (00_setup_istio.sh --restart-app)"
    "$HERE/00_setup_istio.sh" --restart-app
fi

# ---- 4. wait for every app deployment to be Ready -------------------------------
echo "==> waiting for app deployments (default ns)"
for d in $(kc -n default get deploy -o name 2>/dev/null); do
    kc -n default rollout status "$d" --timeout=300s || { echo "WARN: $d not Ready in time" >&2; }
done

# ---- 5. the detector, alongside the cluster -------------------------------------
echo "==> deploying the live detector (gat-detector / kube-system)"
"$HERE/08_deploy_detector.sh" up --no-logs

# ---- 6. summary -----------------------------------------------------------------
GW_PORT="$(kc -n istio-system get svc istio-ingressgateway -o jsonpath='{.spec.ports[?(@.port==80)].nodePort}' 2>/dev/null || true)"
echo
echo "================================================================"
echo " Stack up.  node=$NODE_IP   ingress nodePort=${GW_PORT:-?}"
printf ' app pods   : '; kc -n default get pods --no-headers 2>/dev/null | awk '{r[$3]++} END{for(s in r) printf "%s=%d ",s,r[s]; print ""}'
printf ' detector   : '; kc -n kube-system get pods -l app=gat-detector --no-headers 2>/dev/null | awk '{print $1, $2, $3}'
echo "================================================================"
echo "Next:"
echo "  # 1) provision the Kali attacker VM on the node's L2"
echo "  ./vm/provision_kali_vm.sh"
echo "  # 2) run a labeled attack session over the LAN + score it"
echo "  ./09_attack_from_vm.sh --vm-ip 192.168.49.50 --vm-user kali --split test --build"
echo "  # 3) watch the live detector fire"
echo "  ./08_deploy_detector.sh logs      # or: ./08_deploy_detector.sh alerts"

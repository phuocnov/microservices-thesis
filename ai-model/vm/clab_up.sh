#!/usr/bin/env bash
# Phase-3 bring-up AFTER A MACHINE RESET: start the already-provisioned clab VMs and wait until the
# cluster + app are serving again. Unlike phase2_up.sh (creates the VMs from scratch) and
# clab_recover.sh (installs k3s when it's missing), this assumes the 4 VMs already exist on disk with
# k3s + Istio + the app installed -- a reboot just left them powered off and flushed the host firewall.
# It (1) re-activates the clab network, (2) re-opens the host firewall for clab, (3) starts the 4 VMs,
# (4) waits for the k3s API + 3 Ready nodes + the frontend pod, (5) prints the ingress URL.
#
#   ./clab_up.sh                      # start everything, wait, print the ingress URL
#   ./clab_up.sh --enable-autostart   # also mark the VMs to auto-start on future host boots
#
# Needs: host sudo (firewall) + ssh-agent loaded with the VM key (readiness probes ssh the gateway).
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
VIRSH="virsh -c qemu:///system"
NET=clab; BR=virbr-clab; SUBNET=10.10.0.0/24
GW=clab-gateway; N1=clab-node1; N2=clab-node2; ATK=clab-attacker
GW_IP=10.10.0.10
KCFG="$HERE/clab-kubeconfig.yaml"
AUTOSTART=0; [[ "${1:-}" == "--enable-autostart" ]] && AUTOSTART=1
SSH_OPTS=(-o StrictHostKeyChecking=accept-new -o ConnectTimeout=6 -o LogLevel=ERROR)
KC() { KUBECONFIG="$KCFG" kubectl "$@"; }

# --- sudo once (firewall) + keepalive ---------------------------------------------
if ! sudo -n true 2>/dev/null; then
    echo "==> sudo is needed to re-open the host firewall -- enter your password once:"; sudo -v
fi
( while true; do sleep 50; sudo -n true 2>/dev/null; kill -0 "$$" 2>/dev/null || exit; done ) &
trap 'kill %1 2>/dev/null || true' EXIT

# --- clab network + firewall (same as phase2_up.sh; both lost/stale after a reboot) ----
echo "==> ensuring clab network is active"
$VIRSH net-start "$NET" 2>/dev/null || true
$VIRSH net-list --name 2>/dev/null | grep -qx "$NET" \
    || { echo "ERROR: clab network not active (was it ever provisioned? run phase2_up.sh)." >&2; exit 1; }
echo "==> re-opening host firewall for clab ($SUBNET via $BR)"
sudo iptables -C INPUT   -i "$BR" -j ACCEPT 2>/dev/null || sudo iptables -I INPUT   -i "$BR" -j ACCEPT
sudo iptables -C FORWARD -s "$SUBNET" -j ACCEPT 2>/dev/null || sudo iptables -I FORWARD -s "$SUBNET" -j ACCEPT
sudo iptables -C FORWARD -d "$SUBNET" -j ACCEPT 2>/dev/null || sudo iptables -I FORWARD -d "$SUBNET" -j ACCEPT
sudo iptables -t nat -C POSTROUTING -s "$SUBNET" ! -d "$SUBNET" -j MASQUERADE 2>/dev/null \
    || sudo iptables -t nat -A POSTROUTING -s "$SUBNET" ! -d "$SUBNET" -j MASQUERADE

# --- start the VMs (skip any already running) -------------------------------------
for v in "$GW" "$N1" "$N2" "$ATK"; do
    state="$($VIRSH domstate "$v" 2>/dev/null || echo missing)"
    if [[ "$state" == running ]]; then
        echo "==> $v already running"
    elif [[ "$state" == missing ]]; then
        echo "ERROR: VM '$v' does not exist (destroyed?). Re-provision with phase2_up.sh." >&2; exit 1
    else
        echo "==> starting $v"; $VIRSH start "$v" >/dev/null
    fi
    [[ $AUTOSTART == 1 ]] && $VIRSH autostart "$v" >/dev/null 2>&1 || true
done

# --- wait for the cluster to serve again ------------------------------------------
[[ -f "$KCFG" ]] || { echo "ERROR: $KCFG missing; fetch it with clab_recover.sh or phase2_up.sh." >&2; exit 1; }
echo "==> waiting for k3s API on $GW_IP:6443 ..."
for i in $(seq 1 60); do
    timeout 3 bash -c "echo > /dev/tcp/$GW_IP/6443" 2>/dev/null && break
    sleep 3; [[ $i == 60 ]] && { echo "ERROR: k3s API never came up on $GW_IP:6443." >&2; exit 1; }
done
echo "==> waiting for 3 Ready nodes ..."
for i in $(seq 1 60); do
    ready="$(KC get nodes --no-headers 2>/dev/null | grep -cw Ready)"
    [[ "${ready:-0}" == 3 ]] && break
    sleep 3
done
echo "==> waiting for the frontend pod ..."
KC -n default rollout status deploy/frontend --timeout=180s 2>/dev/null || true

echo
echo "==> nodes:"; KC get nodes -o wide 2>/dev/null
NP="$(KC -n istio-system get svc istio-ingressgateway -o jsonpath='{.spec.ports[?(@.name=="http2")].nodePort}' 2>/dev/null)"
echo
echo "clab is UP. Ingress: http://$GW_IP:${NP:-<nodeport>}/"
echo "    export KUBECONFIG=$KCFG"
echo "    reachability:  ssh ubuntu@10.10.0.50 'curl -s -o /dev/null -w \"%{http_code}\\n\" http://$GW_IP:${NP:-NODEPORT}/'"

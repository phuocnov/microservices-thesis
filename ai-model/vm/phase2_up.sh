#!/usr/bin/env bash
# Phase-2 one-command bring-up: the 'clab' LAN + 4 headless VMs (gateway k3s-server, 2 worker
# agents, 1 attacker), then fetch the cluster's kubeconfig to this host. Istio + the app are a
# separate step (deploy_istio_app.sh) once `kubectl get nodes` shows 3 Ready.
#
#   ./phase2_up.sh            # define clab, create all 4 VMs, wait, fetch kubeconfig
#   ./phase2_up.sh --destroy  # tear down all 4 VMs and the clab network
#
# sudo is used by the per-VM provisioner (qemu-img / virt-install); it will prompt.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
VIRSH="virsh -c qemu:///system"
PROV="$HERE/provision_cluster_vm.sh"
NET=clab; BR=virbr-clab; SUBNET=10.10.0.0/24

GW=clab-gateway;  GW_IP=10.10.0.10
N1=clab-node1;    N1_IP=10.10.0.11
N2=clab-node2;    N2_IP=10.10.0.12
ATK=clab-attacker; ATK_IP=10.10.0.50
RAM_SERVER=3072; RAM_AGENT=3072; RAM_ATK=1536
TOKEN_FILE="$HERE/.clab-token"
KCFG="$HERE/clab-kubeconfig.yaml"
SSH_OPTS=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 -o LogLevel=ERROR)

# --- cache sudo ONCE so the many qemu-img/virt-install calls (incl. in the per-VM
#     provisioner) don't each prompt; a keepalive renews the timestamp for the whole run ----
if ! sudo -n true 2>/dev/null; then
    echo "==> sudo is needed for disk/VM creation -- enter your password once:"
    sudo -v
fi
( while true; do sleep 50; sudo -n true 2>/dev/null; kill -0 "$$" 2>/dev/null || exit; done ) &
trap 'kill %1 2>/dev/null || true' EXIT

if [[ "${1:-}" == "--destroy" ]]; then
    for v in "$ATK" "$N1" "$N2" "$GW"; do "$PROV" --name "$v" --destroy || true; done
    $VIRSH net-destroy "$NET" 2>/dev/null || true
    $VIRSH net-undefine "$NET" 2>/dev/null || true
    rm -f "$TOKEN_FILE" "$KCFG"
    echo "Phase-2 torn down."; exit 0
fi

# --- clab network (idempotent; tolerant of an already-defined/active network) ------
if ! $VIRSH net-info "$NET" >/dev/null 2>&1; then
    echo "==> defining libvirt network '$NET'"
    $VIRSH net-define "$HERE/clab-network.xml"
fi
echo "==> ensuring '$NET' is active + autostart"
$VIRSH net-start "$NET" 2>/dev/null || true          # no-op if already active
$VIRSH net-autostart "$NET" >/dev/null 2>&1 || true
# robust active-check: clab appears in the ACTIVE-network name list
$VIRSH net-list --name 2>/dev/null | grep -qx "$NET" \
    || { echo "ERROR: network '$NET' is not active; check: $VIRSH net-list --all" >&2; exit 1; }

# Open the host firewall for the clab bridge. ufw's INPUT policy drops the VMs' DNS to the dnsmasq
# on 10.10.0.1, and a `FORWARD DROP` policy (ufw + docker) blocks outbound NAT -- which silently
# kills apt/k3s downloads at first boot. These inserts sit ABOVE the ufw/docker chains. (Not
# persistent across reboot / ufw reload, so this re-applies them every run.)
echo "==> ensuring host firewall allows clab ($SUBNET via $BR)"
sudo iptables -C INPUT   -i "$BR" -j ACCEPT 2>/dev/null || sudo iptables -I INPUT   -i "$BR" -j ACCEPT
sudo iptables -C FORWARD -s "$SUBNET" -j ACCEPT 2>/dev/null || sudo iptables -I FORWARD -s "$SUBNET" -j ACCEPT
sudo iptables -C FORWARD -d "$SUBNET" -j ACCEPT 2>/dev/null || sudo iptables -I FORWARD -d "$SUBNET" -j ACCEPT
sudo iptables -t nat -C POSTROUTING -s "$SUBNET" ! -d "$SUBNET" -j MASQUERADE 2>/dev/null \
    || sudo iptables -t nat -A POSTROUTING -s "$SUBNET" ! -d "$SUBNET" -j MASQUERADE

# --- shared k3s join token (reused across re-runs; local lab secret) ---------------
if [[ ! -s "$TOKEN_FILE" ]]; then
    (openssl rand -hex 16 2>/dev/null || head -c16 /dev/urandom | xxd -p) > "$TOKEN_FILE"
    chmod 600 "$TOKEN_FILE"
fi
TOKEN="$(cat "$TOKEN_FILE")"

wait_ready() {  # wait_ready <ip> <label>
    local ip="$1" label="$2" i
    echo "==> waiting for $label ($ip) cloud-init to finish ..."
    for i in $(seq 1 90); do
        if ssh "${SSH_OPTS[@]}" "ubuntu@$ip" 'cat READY' >/dev/null 2>&1; then
            echo "    $label ready."; return 0
        fi
        sleep 10
    done
    echo "    WARN: $label not ready after 15 min; check: ssh ubuntu@$ip 'sudo cloud-init status --long'" >&2
}

echo "==> provisioning gateway (k3s server)"
"$PROV" --role server --name "$GW" --ip "$GW_IP" --token "$TOKEN" --ram "$RAM_SERVER"
wait_ready "$GW_IP" "gateway"

echo "==> provisioning worker agents"
"$PROV" --role agent --name "$N1" --ip "$N1_IP" --server-ip "$GW_IP" --token "$TOKEN" --ram "$RAM_AGENT"
"$PROV" --role agent --name "$N2" --ip "$N2_IP" --server-ip "$GW_IP" --token "$TOKEN" --ram "$RAM_AGENT"

echo "==> provisioning attacker"
"$PROV" --role attacker --name "$ATK" --ip "$ATK_IP" --ram "$RAM_ATK"

wait_ready "$N1_IP" "node1"; wait_ready "$N2_IP" "node2"; wait_ready "$ATK_IP" "attacker"

# --- fetch kubeconfig to the host -------------------------------------------------
echo "==> fetching kubeconfig -> $KCFG"
for i in $(seq 1 12); do
    scp "${SSH_OPTS[@]}" "ubuntu@$GW_IP:kubeconfig.yaml" "$KCFG" 2>/dev/null && break || sleep 5
done

echo
echo "Phase-2 VMs are up. Cluster check:"
echo "    export KUBECONFIG=$KCFG"
echo "    kubectl get nodes -o wide        # expect 3 Ready: $GW (gateway), $N1, $N2"
echo "Next: ./deploy_istio_app.sh          # install Istio + deploy the app spread across node1/node2"
echo "Attacker (known source IP $ATK_IP):  ssh ubuntu@$ATK_IP"

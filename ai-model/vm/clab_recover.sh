#!/usr/bin/env bash
# Recover a clab run whose 3 cluster VMs are UP but k3s never installed because the host firewall
# blocked the clab bridge: ufw's INPUT policy dropped the VMs' DNS to the dnsmasq on 10.10.0.1, and
# a `FORWARD DROP` policy (ufw + docker) blocked outbound NAT -> apt/k3s downloads timed out.
# This (1) opens the host firewall for clab, (2) installs the k3s server + both agents in place
# (unique hostnames so they register distinctly), (3) fetches the kubeconfig and lists the nodes.
# Re-runnable. Needs: host sudo (firewall) + ssh-agent loaded with the VM key (ssh into the VMs).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SUBNET=10.10.0.0/24; BR=virbr-clab
GW=10.10.0.10; N1=10.10.0.11; N2=10.10.0.12
TOKEN="$(cat "$HERE/.clab-token")"
SSH=(ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=8)

echo "==> opening host firewall for clab ($SUBNET via $BR)"
sudo iptables -C INPUT   -i "$BR" -j ACCEPT 2>/dev/null || sudo iptables -I INPUT   -i "$BR" -j ACCEPT
sudo iptables -C FORWARD -s "$SUBNET" -j ACCEPT 2>/dev/null || sudo iptables -I FORWARD -s "$SUBNET" -j ACCEPT
sudo iptables -C FORWARD -d "$SUBNET" -j ACCEPT 2>/dev/null || sudo iptables -I FORWARD -d "$SUBNET" -j ACCEPT
sudo iptables -t nat -C POSTROUTING -s "$SUBNET" ! -d "$SUBNET" -j MASQUERADE 2>/dev/null \
    || sudo iptables -t nat -A POSTROUTING -s "$SUBNET" ! -d "$SUBNET" -j MASQUERADE

echo "==> verifying DNS + internet from the gateway VM"
if ! "${SSH[@]}" ubuntu@"$GW" 'getent hosts get.k3s.io >/dev/null && curl -sf -m 12 -o /dev/null https://get.k3s.io'; then
    echo "ERROR: gateway still has no DNS/internet after the firewall fix; stopping." >&2; exit 1
fi
echo "   net OK"

echo "==> installing k3s SERVER on gateway ($GW)"
"${SSH[@]}" ubuntu@"$GW" "curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC='server --disable traefik --disable servicelb --node-ip=$GW --advertise-address=$GW --tls-san $GW --write-kubeconfig-mode 644 --node-label role=gateway' K3S_TOKEN='$TOKEN' sh -"

for pair in "$N1:clab-node1" "$N2:clab-node2"; do
    ip="${pair%:*}"; host="${pair#*:}"
    echo "==> installing k3s AGENT on $ip ($host)"
    "${SSH[@]}" ubuntu@"$ip" "sudo hostnamectl set-hostname $host; curl -sfL https://get.k3s.io | K3S_URL='https://$GW:6443' K3S_TOKEN='$TOKEN' INSTALL_K3S_EXEC='agent --node-ip=$ip --node-label role=worker' sh -"
done

echo "==> fetching kubeconfig -> $HERE/clab-kubeconfig.yaml"
"${SSH[@]}" ubuntu@"$GW" "sed 's/127.0.0.1/$GW/' /etc/rancher/k3s/k3s.yaml" > "$HERE/clab-kubeconfig.yaml"

echo "==> cluster nodes (agents join within ~30-60s):"
KUBECONFIG="$HERE/clab-kubeconfig.yaml" kubectl get nodes -o wide || true
echo
echo "Done. Use:  export KUBECONFIG=$HERE/clab-kubeconfig.yaml"
echo "NOTE: the firewall rules above are not persistent (lost on reboot / ufw reload); re-run this"
echo "      script, or phase2_up.sh now re-applies them automatically."

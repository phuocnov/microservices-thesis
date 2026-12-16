#!/usr/bin/env bash
# Phase-2 generic VM provisioner: one headless Ubuntu VM on the 'clab' libvirt LAN, by ROLE.
# Reuses the seed-ISO + overlay pattern of provision_attacker_vm.sh, but single-NIC on 'clab'
# (NAT = intra-cluster LAN + internet) with a static IP, and role-specific cloud-init.
#
#   server   : k3s control plane + Istio ingress host   (the "gateway")   cloud-init.k3s-server.yaml
#   agent    : k3s worker that runs the app's services                    cloud-init.k3s-agent.yaml
#   attacker : the LAN attacker with a known static IP                     cloud-init.attacker.yaml
#
# Usage (run the whole set with phase2_up.sh; or one VM at a time):
#   ./provision_cluster_vm.sh --role server   --name clab-gateway --ip 10.10.0.10 --token <T>
#   ./provision_cluster_vm.sh --role agent    --name clab-node1   --ip 10.10.0.11 --server-ip 10.10.0.10 --token <T>
#   ./provision_cluster_vm.sh --role attacker --name clab-attacker --ip 10.10.0.50
#   ./provision_cluster_vm.sh --name clab-node1 --destroy
#
# Prereqs: qemu/libvirt running; the 'clab' network defined+started (phase2_up.sh does this, or
#   virsh -c qemu:///system net-define clab-network.xml && net-start clab && net-autostart clab).
# sudo is used for qemu-img / virt-install / moving files into the libvirt pool (will prompt).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

ROLE=""; NAME=""; IP=""; SERVER_IP=""; TOKEN=""; PUBKEY=""
RAM=3072; VCPUS=2; DISK_GB=14; DESTROY=0
NET=clab
IMG_URL="https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"
POOL_DIR="${LIBVIRT_IMAGES:-/var/lib/libvirt/images}"
VIRSH="virsh -c qemu:///system"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --role) ROLE="$2"; shift 2 ;;
        --name) NAME="$2"; shift 2 ;;
        --ip) IP="$2"; shift 2 ;;
        --server-ip) SERVER_IP="$2"; shift 2 ;;
        --token) TOKEN="$2"; shift 2 ;;
        --pubkey) PUBKEY="$2"; shift 2 ;;
        --ram) RAM="$2"; shift 2 ;;
        --vcpus) VCPUS="$2"; shift 2 ;;
        --disk) DISK_GB="$2"; shift 2 ;;
        --net) NET="$2"; shift 2 ;;
        --image-url) IMG_URL="$2"; shift 2 ;;
        --destroy) DESTROY=1; shift ;;
        -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
done

[[ -n "$NAME" ]] || { echo "ERROR: --name is required." >&2; exit 2; }

if [[ $DESTROY == 1 ]]; then
    echo "==> destroying VM '$NAME'"
    $VIRSH destroy "$NAME" 2>/dev/null || true
    $VIRSH undefine "$NAME" --nvram 2>/dev/null || $VIRSH undefine "$NAME" 2>/dev/null || true
    sudo rm -f "$POOL_DIR/${NAME}.qcow2" "$POOL_DIR/${NAME}-seed.iso" 2>/dev/null || true
    echo "done."; exit 0
fi

case "$ROLE" in
    server)   TEMPLATE="$HERE/cloud-init.k3s-server.yaml" ;;
    agent)    TEMPLATE="$HERE/cloud-init.k3s-agent.yaml" ;;
    attacker) TEMPLATE="$HERE/cloud-init.attacker.yaml" ;;
    *) echo "ERROR: --role must be server|agent|attacker (got '$ROLE')." >&2; exit 2 ;;
esac
[[ -n "$IP" ]] || { echo "ERROR: --ip is required." >&2; exit 2; }
[[ "$ROLE" != agent || -n "$SERVER_IP" ]] || { echo "ERROR: agent needs --server-ip." >&2; exit 2; }
[[ "$ROLE" == attacker || -n "$TOKEN" ]] || { echo "ERROR: server/agent need --token." >&2; exit 2; }

command -v virt-install >/dev/null || { echo "ERROR: virt-install not found." >&2; exit 1; }
$VIRSH version >/dev/null 2>&1 || { echo "ERROR: cannot talk to libvirtd." >&2; exit 1; }
$VIRSH net-info "$NET" >/dev/null 2>&1 || { echo "ERROR: libvirt network '$NET' not found (run phase2_up.sh or net-define clab-network.xml)." >&2; exit 1; }
$VIRSH dominfo "$NAME" >/dev/null 2>&1 && { echo "VM '$NAME' already exists. Remove first:  $0 --name $NAME --destroy" >&2; exit 1; }

# --- SSH key ----------------------------------------------------------------------
if [[ -z "$PUBKEY" ]]; then
    for k in "$HOME/.ssh/id_ed25519.pub" "$HOME/.ssh/id_rsa.pub"; do
        [[ -f "$k" ]] && { PUBKEY="$(cat "$k")"; break; }
    done
fi
[[ -n "$PUBKEY" ]] || { echo "ERROR: no SSH public key (ssh-keygen -t ed25519) or pass --pubkey." >&2; exit 1; }

# --- deterministic MAC from the IP's last octet -----------------------------------
LAST="${IP##*.}"
MAC=$(printf '52:54:00:c1:ab:%02x' "$LAST")

# --- base image + overlay ---------------------------------------------------------
BASE="$POOL_DIR/noble-server-cloudimg-amd64.img"
DISK="$POOL_DIR/${NAME}.qcow2"
if [[ ! -f "$BASE" ]]; then
    echo "==> downloading Ubuntu cloud image -> $BASE"
    tmp="$(mktemp)"; curl -fSL -o "$tmp" "$IMG_URL"; sudo mv "$tmp" "$BASE"
fi
echo "==> creating ${DISK_GB}G overlay -> $DISK"
sudo qemu-img create -f qcow2 -F qcow2 -b "$BASE" "$DISK" "${DISK_GB}G" >/dev/null

# --- render cloud-init + static network-config ------------------------------------
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
sed -e "s|__SSH_PUBKEY__|${PUBKEY//|/\\|}|" \
    -e "s|__IP__|${IP}|g" \
    -e "s|__SERVER_IP__|${SERVER_IP}|g" \
    -e "s|__TOKEN__|${TOKEN}|g" \
    "$TEMPLATE" > "$WORK/user-data"
cat > "$WORK/network-config" <<EOF
version: 2
ethernets:
  lan:
    match:
      macaddress: "$MAC"
    dhcp4: false
    addresses: [$IP/24]
    routes:
      - to: default
        via: 10.10.0.1
    nameservers:
      addresses: [10.10.0.1, 8.8.8.8]
EOF
cat > "$WORK/meta-data" <<EOF
instance-id: ${NAME}-$(date +%s)
local-hostname: ${NAME}
EOF

SEED="$POOL_DIR/${NAME}-seed.iso"
echo "==> building NoCloud seed (label cidata) -> $SEED"
if command -v cloud-localds >/dev/null; then
    cloud-localds --network-config="$WORK/network-config" "$WORK/seed.iso" "$WORK/user-data" "$WORK/meta-data"
elif command -v xorrisofs >/dev/null; then
    (cd "$WORK" && xorrisofs -quiet -output seed.iso -volid cidata -joliet -rock user-data meta-data network-config)
elif command -v genisoimage >/dev/null; then
    (cd "$WORK" && genisoimage -quiet -output seed.iso -volid cidata -joliet -rock user-data meta-data network-config)
else
    echo "ERROR: need cloud-localds / xorrisofs / genisoimage to build the seed ISO." >&2; exit 1
fi
sudo mv "$WORK/seed.iso" "$SEED"

echo "==> creating VM '$NAME' (role=$ROLE ip=$IP net=$NET ram=${RAM} vcpus=$VCPUS)"
sudo virt-install \
    --connect qemu:///system \
    --name "$NAME" \
    --memory "$RAM" --vcpus "$VCPUS" \
    --cpu host-passthrough \
    --disk "path=$DISK,format=qcow2,bus=virtio" \
    --disk "path=$SEED,device=cdrom" \
    --os-variant ubuntu24.04 \
    --network network="$NET",model=virtio,mac="$MAC" \
    --graphics none --noautoconsole --import

echo "==> '$NAME' created. cloud-init runs on first boot (k3s install / tools: ~1-3 min)."
echo "    SSH: ssh ubuntu@$IP   |   ready: ssh ubuntu@$IP 'cat READY'"

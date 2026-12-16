#!/usr/bin/env bash
# Provision the external attacker VM (KVM/libvirt) used to prove model.pt detects real attacks.
# See docs/build_dataset/vm-attacker.md for the full walkthrough.
#
# What it does:
#   - downloads an Ubuntu cloud image (cached) and makes a per-VM qcow2 overlay
#   - renders cloud-init (injects YOUR ssh pubkey) that installs the attack toolbox
#   - creates a VM with TWO NICs: NAT (internet) + a bridge onto the minikube docker bridge,
#     so the VM sits on the node's L2 (192.168.49.0/24) and attacks it with its REAL source IP
#
# Usage:
#   ./provision_attacker_vm.sh                 # create VM 'attacker-vm' at 192.168.49.50
#   ./provision_attacker_vm.sh --ip 192.168.49.50 --name attacker-vm
#   ./provision_attacker_vm.sh --bridge br-xxxxxxxxxxxx   # override bridge autodetect
#   ./provision_attacker_vm.sh --destroy       # remove the VM and its overlay disk
#
# Prereqs: qemu/libvirt installed and libvirtd running; the minikube cluster started
# (so the docker bridge exists). Arch:  sudo pacman -S qemu-full libvirt virt-manager dnsmasq edk2-ovmf
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

NAME=attacker-vm
IP=192.168.49.50
BRIDGE=""
RAM=2048
VCPUS=2
DISK_GB=12
PUBKEY=""
IMG_URL="https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"
POOL_DIR="${LIBVIRT_IMAGES:-/var/lib/libvirt/images}"
MAC_NAT="52:54:00:49:00:01"
MAC_ATK="52:54:00:49:00:50"
DESTROY=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --name) NAME="$2"; shift 2 ;;
        --ip) IP="$2"; shift 2 ;;
        --bridge) BRIDGE="$2"; shift 2 ;;
        --ram) RAM="$2"; shift 2 ;;
        --vcpus) VCPUS="$2"; shift 2 ;;
        --disk) DISK_GB="$2"; shift 2 ;;
        --pubkey) PUBKEY="$2"; shift 2 ;;
        --image-url) IMG_URL="$2"; shift 2 ;;
        --destroy) DESTROY=1; shift ;;
        -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
done

VIRSH="virsh -c qemu:///system"

if [[ $DESTROY == 1 ]]; then
    echo "==> destroying VM '$NAME'"
    $VIRSH destroy "$NAME" 2>/dev/null || true
    $VIRSH undefine "$NAME" --nvram 2>/dev/null || $VIRSH undefine "$NAME" 2>/dev/null || true
    sudo rm -f "$POOL_DIR/${NAME}.qcow2" "$POOL_DIR/${NAME}-seed.iso" 2>/dev/null || true
    echo "done."
    exit 0
fi

command -v virt-install >/dev/null || { echo "ERROR: virt-install not found (install libvirt/virt-manager)." >&2; exit 1; }
$VIRSH version >/dev/null 2>&1 || { echo "ERROR: cannot talk to libvirtd (is it running? are you in the 'libvirt' group?)." >&2; exit 1; }

# --- SSH key ----------------------------------------------------------------------
if [[ -z "$PUBKEY" ]]; then
    for k in "$HOME/.ssh/id_ed25519.pub" "$HOME/.ssh/id_rsa.pub"; do
        [[ -f "$k" ]] && { PUBKEY="$(cat "$k")"; break; }
    done
fi
[[ -n "$PUBKEY" ]] || { echo "ERROR: no SSH public key found. Generate one (ssh-keygen -t ed25519) or pass --pubkey." >&2; exit 1; }

# --- find the minikube docker bridge ----------------------------------------------
if [[ -z "$BRIDGE" ]]; then
    command -v docker >/dev/null || { echo "ERROR: docker not found; pass --bridge explicitly." >&2; exit 1; }
    net_id="$(docker network inspect minikube -f '{{.Id}}' 2>/dev/null || true)"
    [[ -n "$net_id" ]] || { echo "ERROR: docker network 'minikube' not found. Start the cluster first (minikube start)." >&2; exit 1; }
    BRIDGE="br-${net_id:0:12}"
fi
ip -br link show "$BRIDGE" >/dev/null 2>&1 || { echo "ERROR: bridge '$BRIDGE' does not exist on the host. Is minikube running?" >&2; exit 1; }
echo "==> minikube docker bridge: $BRIDGE"

if $VIRSH dominfo "$NAME" >/dev/null 2>&1; then
    echo "VM '$NAME' already exists. Remove it first:  $0 --destroy" >&2; exit 1
fi

# --- base image + overlay ---------------------------------------------------------
BASE="$POOL_DIR/noble-server-cloudimg-amd64.img"
DISK="$POOL_DIR/${NAME}.qcow2"
if [[ ! -f "$BASE" ]]; then
    echo "==> downloading Ubuntu cloud image -> $BASE"
    tmp="$(mktemp)"; curl -fSL -o "$tmp" "$IMG_URL"; sudo mv "$tmp" "$BASE"
fi
echo "==> creating ${DISK_GB}G overlay disk -> $DISK"
sudo qemu-img create -f qcow2 -F qcow2 -b "$BASE" "$DISK" "${DISK_GB}G" >/dev/null

# --- render cloud-init + build a proper NoCloud seed ISO --------------------------
# We build the seed ourselves (label 'cidata') instead of using `virt-install --cloud-init`,
# which on some libvirt versions applies network-config but drops/mangles user-data (VM comes
# up on the right IP but with no SSH key and no tools). A self-built cidata ISO is read reliably.
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
sed "s|__SSH_PUBKEY__|${PUBKEY//|/\\|}|" "$HERE/cloud-init.user-data" > "$WORK/user-data"
cp "$HERE/cloud-init.network-config" "$WORK/network-config"
cat > "$WORK/meta-data" <<EOF
instance-id: ${NAME}-$(date +%s)
local-hostname: ${NAME}
EOF

SEED="$POOL_DIR/${NAME}-seed.iso"
echo "==> building NoCloud seed (label cidata) -> $SEED"
if command -v cloud-localds >/dev/null; then
    cloud-localds --network-config="$WORK/network-config" "$WORK/seed.iso" "$WORK/user-data" "$WORK/meta-data"
elif command -v genisoimage >/dev/null; then
    (cd "$WORK" && genisoimage -quiet -output seed.iso -volid cidata -joliet -rock user-data meta-data network-config)
elif command -v xorrisofs >/dev/null; then
    (cd "$WORK" && xorrisofs -quiet -output seed.iso -volid cidata -joliet -rock user-data meta-data network-config)
elif command -v mkisofs >/dev/null; then
    (cd "$WORK" && mkisofs -quiet -output seed.iso -volid cidata -joliet -rock user-data meta-data network-config)
else
    echo "ERROR: need one of cloud-localds / genisoimage / xorrisofs / mkisofs to build the seed ISO." >&2; exit 1
fi
sudo mv "$WORK/seed.iso" "$SEED"

echo "==> creating VM '$NAME' (ip=$IP, bridge=$BRIDGE)"
sudo virt-install \
    --connect qemu:///system \
    --name "$NAME" \
    --memory "$RAM" --vcpus "$VCPUS" \
    --cpu host-passthrough \
    --disk "path=$DISK,format=qcow2,bus=virtio" \
    --disk "path=$SEED,device=cdrom" \
    --os-variant ubuntu24.04 \
    --network network=default,model=virtio,mac="$MAC_NAT" \
    --network bridge="$BRIDGE",model=virtio,mac="$MAC_ATK" \
    --graphics none --noautoconsole --import

cat <<EOF

==> VM '$NAME' created. cloud-init installs the tools on first boot (~1-2 min).
    Attack-path IP : $IP   (what the detector sees as the attacker source IP)
    SSH            : ssh ubuntu@$IP            # from THIS host (host is on $BRIDGE)
    Readiness      : ssh ubuntu@$IP 'cat READY && which hping3 nmap ffuf wrk slowhttptest'
    Reach the node : ssh ubuntu@$IP 'ping -c1 \$(minikube ip 2>/dev/null || echo 192.168.49.2)'

Next: run a session from ai-model/:   ./09_attack_from_vm.sh --vm-ip $IP --split test --build
To remove it later:                   $0 --destroy
EOF

#!/usr/bin/env bash
# Provision the Kali Linux GUI attacker VM (KVM/libvirt) used to prove model.pt detects a real attacker.
# See docs/build_dataset/vm-attacker.md for the full walkthrough.
#
# It uses Kali's OFFICIAL PREBUILT qemu image (desktop + user `kali`) and bakes the attack setup in
# OFFLINE with virt-customize (no cloud-init -- avoids the NoCloud-seed problems the Ubuntu VM hit):
#   - injects YOUR ssh public key for `kali`, enables sshd, grants `kali` passwordless sudo
#     (hping3 / nmap -sS need root; 09_attack_from_vm.sh prefixes raw attacks with sudo)
#   - installs the tools Kali doesn't ship (wrk, ffuf, slowhttptest) on first boot over the NAT NIC
#   - drops the fuzz.txt / inj.txt wordlists into /home/kali
#   - pins a static 192.168.49.50/24 on the NIC bridged to the minikube node's L2 (real source IP ->
#     node eth0, which the capture/labeler and live detector need)
# The VM gets a SPICE graphical console (open with: virt-viewer attacker-kali  OR  virt-manager).
#
# Usage:
#   sudo ./provision_kali_vm.sh                      # create 'attacker-kali' at 192.168.49.50
#   sudo ./provision_kali_vm.sh --image-url <URL>    # use a specific Kali qemu .7z (see kali.org/get-kali)
#   sudo ./provision_kali_vm.sh --destroy            # remove the VM and its overlay disk
#
# Prereqs: qemu/libvirt running; guestfs-tools (virt-customize); 7z (p7zip or 7zip); the minikube cluster
# started (so the docker bridge exists).  Arch:  sudo pacman -S guestfs-tools p7zip
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

NAME=attacker-kali
IP=192.168.49.50
USER=kali
BRIDGE=""
RAM=4096
VCPUS=2
PUBKEY_FILE=""
# Kali prebuilt "Virtual Machines" image for QEMU. The /current/ path always holds the latest release, but
# the filename carries the version -- bump it (or pass --image-url) when Kali cuts a new release.
# Browse https://cdimage.kali.org/current/ (or kali.org/get-kali -> Virtual Machines -> QEMU) for the name.
IMG_URL="https://cdimage.kali.org/current/kali-linux-2026.3-qemu-amd64.7z"
POOL_DIR="${LIBVIRT_IMAGES:-/var/lib/libvirt/images}"
MAC_NAT="52:54:00:4b:00:01"
MAC_ATK="52:54:00:4b:00:50"
DESTROY=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --name) NAME="$2"; shift 2 ;;
        --ip) IP="$2"; shift 2 ;;
        --user) USER="$2"; shift 2 ;;
        --bridge) BRIDGE="$2"; shift 2 ;;
        --ram) RAM="$2"; shift 2 ;;
        --vcpus) VCPUS="$2"; shift 2 ;;
        --pubkey-file) PUBKEY_FILE="$2"; shift 2 ;;
        --image-url) IMG_URL="$2"; shift 2 ;;
        --destroy) DESTROY=1; shift ;;
        -h|--help) sed -n '2,27p' "$0"; exit 0 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
done

VIRSH="virsh -c qemu:///system"

if [[ $DESTROY == 1 ]]; then
    echo "==> destroying VM '$NAME'"
    $VIRSH destroy "$NAME" 2>/dev/null || true
    $VIRSH undefine "$NAME" --nvram 2>/dev/null || $VIRSH undefine "$NAME" 2>/dev/null || true
    rm -f "$POOL_DIR/${NAME}.qcow2" 2>/dev/null || true
    echo "done. (the cached Kali base image is kept: $POOL_DIR/kali-base.qcow2)"
    exit 0
fi

# --- tool checks -----------------------------------------------------------------
command -v virt-install   >/dev/null || { echo "ERROR: virt-install not found (install libvirt/virt-install)." >&2; exit 1; }
command -v virt-customize >/dev/null || { echo "ERROR: virt-customize not found. Install guestfs-tools:  sudo pacman -S guestfs-tools" >&2; exit 1; }
SZ="$(command -v 7z || command -v 7za || command -v 7zr || true)"
[[ -n "$SZ" ]] || { echo "ERROR: 7z not found. Install p7zip:  sudo pacman -S p7zip" >&2; exit 1; }
$VIRSH version >/dev/null 2>&1 || { echo "ERROR: cannot talk to libvirtd (running? in the 'libvirt' group, or use sudo?)." >&2; exit 1; }

# --- resolve the SSH public key (works under sudo via SUDO_USER) ------------------
if [[ -z "$PUBKEY_FILE" ]]; then
    for cand in "${SUDO_USER:+/home/$SUDO_USER/.ssh/id_ed25519.pub}" \
                "${SUDO_USER:+/home/$SUDO_USER/.ssh/id_rsa.pub}" \
                "$HOME/.ssh/id_ed25519.pub" "$HOME/.ssh/id_rsa.pub"; do
        [[ -n "$cand" && -f "$cand" ]] && { PUBKEY_FILE="$cand"; break; }
    done
fi
[[ -f "$PUBKEY_FILE" ]] || { echo "ERROR: no SSH public key found. Generate one (ssh-keygen -t ed25519) or pass --pubkey-file." >&2; exit 1; }
echo "==> ssh key: $PUBKEY_FILE"

# --- find the minikube docker bridge ----------------------------------------------
if [[ -z "$BRIDGE" ]]; then
    command -v docker >/dev/null || { echo "ERROR: docker not found; pass --bridge explicitly." >&2; exit 1; }
    net_id="$(docker network inspect minikube -f '{{.Id}}' 2>/dev/null || true)"
    [[ -n "$net_id" ]] || { echo "ERROR: docker network 'minikube' not found. Start the cluster first (minikube start / deploy_all.sh)." >&2; exit 1; }
    BRIDGE="br-${net_id:0:12}"
fi
ip -br link show "$BRIDGE" >/dev/null 2>&1 || { echo "ERROR: bridge '$BRIDGE' does not exist on the host. Is minikube running?" >&2; exit 1; }
echo "==> minikube docker bridge: $BRIDGE"

$VIRSH dominfo "$NAME" >/dev/null 2>&1 && { echo "VM '$NAME' already exists. Remove it first:  sudo $0 --destroy" >&2; exit 1; }

# --- Kali base image (download + extract once, cached) ----------------------------
BASE="$POOL_DIR/kali-base.qcow2"
DISK="$POOL_DIR/${NAME}.qcow2"
if [[ ! -f "$BASE" ]]; then
    # Download + extract on the pool's filesystem (NOT /tmp, which is a small tmpfs that can't hold the
    # 3.6 GB archive + the ~15 GB extracted qcow2). Resumable (-C -) if a previous run was interrupted.
    DL="$POOL_DIR/kali-qemu-dl.7z"; exdir="$POOL_DIR/kali-extract"
    echo "==> downloading Kali prebuilt qemu image (~3.6 GB) -> $DL"
    curl -fSL --retry 3 -C - -o "$DL" "$IMG_URL"
    echo "==> extracting -> $exdir"
    rm -rf "$exdir"; mkdir -p "$exdir"
    "$SZ" x -y -o"$exdir" "$DL" >/dev/null
    q="$(find "$exdir" -name '*.qcow2' | head -1)"
    [[ -n "$q" ]] || { echo "ERROR: no .qcow2 inside the archive (is this the QEMU image?)." >&2; exit 1; }
    mv "$q" "$BASE"
    rm -rf "$exdir" "$DL"
fi
echo "==> creating overlay disk -> $DISK"
qemu-img create -f qcow2 -F qcow2 -b "$BASE" "$DISK" >/dev/null

# --- stage the files virt-customize will bake in ----------------------------------
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT

printf '%s ALL=(ALL) NOPASSWD:ALL\n' "$USER" > "$WORK/90-$USER-nopasswd"

cat > "$WORK/attack.nmconnection" <<EOF
[connection]
id=attack
type=ethernet
autoconnect=true

[ethernet]
mac-address=$MAC_ATK

[ipv4]
method=manual
address1=$IP/24

[ipv6]
method=ignore
EOF

cat > "$WORK/fuzz.txt" <<'EOF'
admin
login
.env
.git/config
api
actuator
actuator/health
metrics
debug
config
backup
robots.txt
swagger
swagger-ui
健康
%2e%2e%2f
EOF

cat > "$WORK/inj.txt" <<'EOF'
1' OR '1'='1
1%27%20OR%201=1--
<script>alert(1)</script>
%3Cscript%3Ealert(1)%3C/script%3E
../../../../etc/passwd
%2e%2e%2f%2e%2e%2fetc%2fpasswd
`id`
;cat /etc/passwd
${jndi:ldap://x}
EOF

cat > "$WORK/firstboot.sh" <<'EOF'
#!/bin/sh
# Install the attack tools Kali doesn't ship by default, over the NAT NIC, on first boot.
for i in $(seq 1 30); do ping -c1 -W2 8.8.8.8 >/dev/null 2>&1 && break; sleep 2; done
export DEBIAN_FRONTEND=noninteractive
apt-get update -y || true
apt-get install -y wrk ffuf slowhttptest || true
# fallback: pinned ffuf static binary if the package wasn't available
command -v ffuf >/dev/null 2>&1 || {
    curl -fsSL -o /tmp/ffuf.tgz https://github.com/ffuf/ffuf/releases/download/v2.1.0/ffuf_2.1.0_linux_amd64.tar.gz &&
    tar -xzf /tmp/ffuf.tgz -C /usr/local/bin ffuf && chmod +x /usr/local/bin/ffuf && rm -f /tmp/ffuf.tgz; }
echo 'attacker-kali tools ready' > /home/kali/READY
chown kali:kali /home/kali/READY
EOF
chmod +x "$WORK/firstboot.sh"

# --- bake it all into the overlay (offline) ---------------------------------------
echo "==> customizing the image (ssh key, sudo, wordlists, static IP, tool install on first boot)"
virt-customize -a "$DISK" \
    --ssh-inject "$USER:file:$PUBKEY_FILE" \
    --run-command 'systemctl enable ssh || true' \
    --copy-in "$WORK/90-$USER-nopasswd:/etc/sudoers.d" \
    --chmod "0440:/etc/sudoers.d/90-$USER-nopasswd" \
    --copy-in "$WORK/attack.nmconnection:/etc/NetworkManager/system-connections" \
    --chmod "0600:/etc/NetworkManager/system-connections/attack.nmconnection" \
    --copy-in "$WORK/fuzz.txt:/home/$USER" \
    --copy-in "$WORK/inj.txt:/home/$USER" \
    --run-command "chown $USER:$USER /home/$USER/fuzz.txt /home/$USER/inj.txt" \
    --firstboot "$WORK/firstboot.sh"

# --- create the VM ----------------------------------------------------------------
echo "==> creating VM '$NAME' (ip=$IP, bridge=$BRIDGE, SPICE GUI)"
virt-install \
    --connect qemu:///system \
    --name "$NAME" \
    --memory "$RAM" --vcpus "$VCPUS" \
    --cpu host-passthrough \
    --disk "path=$DISK,format=qcow2,bus=virtio" \
    --os-variant debian12 \
    --network network=default,model=virtio,mac="$MAC_NAT" \
    --network bridge="$BRIDGE",model=virtio,mac="$MAC_ATK" \
    --graphics spice --video qxl --channel spicevmc \
    --noautoconsole --import

cat <<EOF

==> VM '$NAME' created. First boot installs wrk/ffuf/slowhttptest over NAT (~1-2 min).
    GUI            : virt-viewer $NAME        (or open it in virt-manager)   [login: kali / kali]
    Attack-path IP : $IP   (what the detector sees as the attacker source IP)
    SSH            : ssh $USER@$IP            # from THIS host (host is on $BRIDGE)
    Readiness      : ssh $USER@$IP 'cat READY && which hping3 nmap ffuf wrk slowhttptest'
    Reach the node : ssh $USER@$IP 'ping -c1 \$(minikube ip 2>/dev/null || echo 192.168.49.2)'

Next: run a LAN attack session from ai-model/:
    ./09_attack_from_vm.sh --vm-ip $IP --vm-user $USER --split test --build
To remove it later:
    sudo $0 --destroy
EOF

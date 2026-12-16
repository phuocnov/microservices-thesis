#!/usr/bin/env bash
# clab_fusion_capture.sh — capture ONE LABELED clab session for training the fusion stacker (Phase B).
#
# Runs on the HOST. While capturing both views, it drives a scheduled attack sequence from the attacker
# VM and records exact start/end timestamps, so every flow/request can be labeled:
#   L3/4 : tcpdump on virbr-clab -> rotating pcaps -> (04_pcap_to_flows.sh) -> dataset/netflows.csv
#   L7   : stream Istio JSON access logs -> (build_dataset.py) -> dataset/requests.csv
#   labels.csv : one window per attack  (source_ip=attacker for netflows, match_ua=atk-<type> for requests)
# Benign windows = the GAP gaps (only the loadgenerator runs; attacker idle).
#
# Produce TWO sessions, then train:
#   ./vm/clab_fusion_capture.sh --split val
#   ./vm/clab_fusion_capture.sh --split test
#   ./vm/clab_fusion_train.sh                     # -> model_fused.pkl
#
# Prereqs: cluster up + externalTrafficPolicy=Local (Bước 00.3b), ssh-agent loaded, attack_local.sh on the
# attacker (Bước 00.4), host tcpdump + docker/flowtools:local, the repo .venv. Needs one sudo (tcpdump).
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
AI="$(cd "$HERE/.." && pwd)"
export KUBECONFIG="${KUBECONFIG:-$HERE/clab-kubeconfig.yaml}"
PY="$AI/.venv/bin/python"

SPLIT=val
GW_IP=10.10.0.10
ATK_IP=10.10.0.50
ATK_USER=ubuntu
IFACE=virbr-clab
DUR=25                 # seconds per attack
GAP=30                 # seconds of clean (benign-only) traffic between attacks
ROUNDS=2
LIST_DEFAULT="port_scan syn_flood udp_flood icmp_flood http_flood injection brute_force"
LIST=""
OUT=""
SSH_OPTS=(-o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)

while [[ $# -gt 0 ]]; do
    case "$1" in
        --split) SPLIT="$2"; shift 2 ;;
        --out) OUT="$2"; shift 2 ;;
        --dur) DUR="$2"; shift 2 ;;
        --gap) GAP="$2"; shift 2 ;;
        --rounds) ROUNDS="$2"; shift 2 ;;
        --only) LIST="$(echo "$2" | tr ',' ' ')"; shift 2 ;;
        --gw) GW_IP="$2"; shift 2 ;;
        --attacker) ATK_IP="$2"; shift 2 ;;
        -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
done
case "$SPLIT" in train|val|test) ;; *) echo "--split must be train|val|test" >&2; exit 2 ;; esac
[[ -n "$LIST" ]] || LIST="$LIST_DEFAULT"
[[ -n "$OUT" ]] || OUT="$AI/session_${SPLIT}_$(date -u +%Y%m%dT%H%M%SZ)"
ATK="$ATK_USER@$ATK_IP"
PCAP_DIR="$OUT/pcaps"; LOG_DIR="$OUT/logs"; DS="$OUT/dataset"; LABELS="$OUT/labels.csv"
mkdir -p "$PCAP_DIR" "$LOG_DIR" "$DS"

mark() { date -u +%Y-%m-%dT%H:%M:%S.%3NZ; }

# ---- preflight ------------------------------------------------------------------
command -v tcpdump >/dev/null || { echo "ERROR: tcpdump not installed (sudo pacman -S tcpdump)." >&2; exit 1; }
ip -br link show "$IFACE" >/dev/null 2>&1 || { echo "ERROR: $IFACE not found (clab up?)." >&2; exit 1; }
kubectl get nodes >/dev/null 2>&1 || { echo "ERROR: cluster unreachable via $KUBECONFIG." >&2; exit 1; }
ssh "${SSH_OPTS[@]}" "$ATK" 'test -x /home/ubuntu/attack_local.sh' 2>/dev/null || {
    echo "==> copying attack_local.sh to the attacker"
    scp "${SSH_OPTS[@]}" "$HERE/attack_local.sh" "$ATK:/tmp/attack_local.sh" >/dev/null
    ssh "${SSH_OPTS[@]}" "$ATK" 'sudo mv /tmp/attack_local.sh /home/ubuntu/ && sudo chown ubuntu:ubuntu /home/ubuntu/attack_local.sh && chmod +x /home/ubuntu/attack_local.sh' \
        || { echo "ERROR: could not place attack_local.sh on the attacker." >&2; exit 1; }
}
docker image inspect flowtools:local >/dev/null 2>&1 || {
    echo "==> building flowtools:local (Argus) ..."; docker build -f "$AI/Dockerfile.flowtools" -t flowtools:local "$AI" >/dev/null; }

echo "==> session $SPLIT -> $OUT"
echo "    attacks: $LIST  x$ROUNDS rounds | dur ${DUR}s | gap ${GAP}s"

# ---- snapshot pod IP -> service (for build_dataset request resolution) ----------
kubectl get pods -A -o json > "$OUT/pods.json" 2>/dev/null || echo "WARN: pod snapshot failed (internal-service names will be unknown)"

# ---- start captures -------------------------------------------------------------
sudo -v
( while true; do sleep 50; sudo -n true 2>/dev/null; kill -0 "$$" 2>/dev/null || exit; done ) &
KEEPALIVE=$!
PIDS=()
cleanup() {
    echo; echo "==> stopping capture"
    sudo pkill -f "tcpdump -i $IFACE -n -s 128 -w $PCAP_DIR" 2>/dev/null || true
    for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done
    kill "$KEEPALIVE" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "==> tcpdump on $IFACE -> $PCAP_DIR"
sudo tcpdump -i "$IFACE" -n -s 128 -w "$PCAP_DIR/cap-%Y%m%d-%H%M%S.pcap" -G 60 -W 120 \
     'ip and not port 22' >/dev/null 2>&1 &
PIDS+=($!)
echo "==> streaming Istio access logs -> $LOG_DIR"
( kubectl -n istio-system logs -f deploy/istio-ingressgateway --tail=0 >> "$LOG_DIR/ingress.log" 2>/dev/null ) & PIDS+=($!)
( kubectl -n default logs -f -l app=frontend -c istio-proxy --tail=0 --max-log-requests=20 >> "$LOG_DIR/frontend.log" 2>/dev/null ) & PIDS+=($!)

# ---- labels header + benign warm-up ---------------------------------------------
echo "start_time,end_time,label,source_ip,match_ua,notes" > "$LABELS"
echo "==> warm-up ${GAP}s (benign baseline: loadgenerator only)"; sleep "$GAP"

ua_for() { case "$1" in http_flood|injection|brute_force) echo "atk-$1" ;; *) echo "" ;; esac; }

for r in $(seq 1 "$ROUNDS"); do
    for a in $LIST; do
        t0="$(mark)"
        echo; echo "=== round $r [$a] $t0 ==="
        ssh "${SSH_OPTS[@]}" "$ATK" "DUR=$DUR GAP=0 /home/ubuntu/attack_local.sh --gw $GW_IP --only $a" 2>&1 | tail -3 | sed 's/^/    /'
        t1="$(mark)"
        echo "$t0,$t1,$a,$ATK_IP,$(ua_for "$a"),round$r" >> "$LABELS"
        echo "    labeled window [$t0 .. $t1]  gap ${GAP}s"
        sleep "$GAP"
    done
done

echo; echo "==> flushing captures (5s)"; sleep 5
cleanup; trap - EXIT INT TERM

# ---- build the two labeled view tables ------------------------------------------
echo; echo "==> [netflows] Argus on pcaps + label by source_ip/time"
"$AI/04_pcap_to_flows.sh" "$PCAP_DIR" "$LABELS" "$DS/netflows.csv"

echo; echo "==> [requests] build_dataset on Istio logs + label by match_ua/source_ip"
"$PY" "$AI/build_dataset.py" --logs "$LOG_DIR" --pods "$OUT/pods.json" --labels "$LABELS" --out_dir "$DS"

echo; echo "==> session ready: $OUT"
echo "    netflows: $(wc -l < "$DS/netflows.csv" 2>/dev/null || echo 0) rows | requests: $(wc -l < "$DS/requests.csv" 2>/dev/null || echo 0) rows"
echo "    labels:"; sed 's/^/      /' "$LABELS"
echo
echo "Next: capture the OTHER split too, then train:"
echo "    ./vm/clab_fusion_capture.sh --split $([[ $SPLIT == val ]] && echo test || echo val)"
echo "    ./vm/clab_fusion_train.sh"

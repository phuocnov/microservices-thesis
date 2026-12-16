#!/usr/bin/env bash
# Phase-2 Step D: run the fused live detector ON THE HOST against the clab cluster.
#
# The host sits on the clab LAN bridge (virbr-clab, 10.10.0.1), so it can tap BOTH views without
# touching the VMs:
#   L3/4 : tcpdump on virbr-clab -> rotating pcaps -> Argus -> netflows (floods/scans/attacker IP)
#   L7   : stream the Istio access logs (JSON) from the ingress gateway + frontend sidecar
# and feeds them to live_detect_fused.py --watch (model_l34 (+) model_l7, fused per --rule or a
# trained --fusion pkl). Alerts print per (client, 60s window) and append to an alerts CSV.
#
#   ./capture_and_detect.sh                      # OR-rule fusion (works with no trained stacker)
#   ./capture_and_detect.sh --fusion ../model_fused.pkl   # once you've trained the stacker
#   ./capture_and_detect.sh --rule mean --device cpu
#
# Prereqs: the cluster is up (deploy_istio_app.sh done); docker + flowtools:local for Argus
# (built here if missing). tcpdump needs root -> one sudo prompt. Ctrl-C stops everything.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
AI="$(cd "$HERE/.." && pwd)"
export KUBECONFIG="${KUBECONFIG:-$HERE/clab-kubeconfig.yaml}"

IFACE=virbr-clab
RUN_DIR="$AI/clab-run"
FUSION="$AI/model_fused.pkl"       # used only if it exists; else rule-based
RULE=or
DEVICE=cuda
ARGUS=docker                        # host has no native Argus; flowtools:local image supplies it
ROTATE=60
while [[ $# -gt 0 ]]; do
    case "$1" in
        --iface) IFACE="$2"; shift 2 ;;
        --run-dir) RUN_DIR="$2"; shift 2 ;;
        --fusion) FUSION="$2"; shift 2 ;;
        --rule) RULE="$2"; shift 2 ;;
        --device) DEVICE="$2"; shift 2 ;;
        --argus) ARGUS="$2"; shift 2 ;;
        -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
done
PCAP_DIR="$RUN_DIR/cap"; LOG_DIR="$RUN_DIR/logs"; ALERTS="$RUN_DIR/fused_alerts.csv"; FEED="$RUN_DIR/fused_feed.jsonl"
mkdir -p "$PCAP_DIR" "$LOG_DIR"

command -v tcpdump >/dev/null || { echo "ERROR: tcpdump not installed." >&2; exit 1; }
ip -br link show "$IFACE" >/dev/null 2>&1 || { echo "ERROR: interface $IFACE not found (is clab up?)." >&2; exit 1; }
kubectl get nodes >/dev/null 2>&1 || { echo "ERROR: cluster unreachable via $KUBECONFIG." >&2; exit 1; }
[[ -f "$AI/model_l34.pt" && -f "$AI/model_l7.pt" ]] || { echo "ERROR: model_l34.pt / model_l7.pt missing in $AI." >&2; exit 1; }

if [[ "$ARGUS" == docker ]]; then
    docker image inspect flowtools:local >/dev/null 2>&1 || {
        echo "==> building flowtools:local (Argus) ..."; docker build -f "$AI/Dockerfile.flowtools" -t flowtools:local "$AI"; }
fi

# one sudo prompt for tcpdump; keepalive for the session
sudo -v
( while true; do sleep 50; sudo -n true 2>/dev/null; kill -0 "$$" 2>/dev/null || exit; done ) &

PIDS=()
cleanup() { echo; echo "==> stopping capture"; sudo pkill -f "tcpdump -i $IFACE" 2>/dev/null || true
            for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done; kill %1 2>/dev/null || true; }
trap cleanup EXIT INT TERM

# --- L3/4: rotating pcaps on the clab bridge --------------------------------------
echo "==> tcpdump on $IFACE -> $PCAP_DIR (rotate ${ROTATE}s)"
sudo tcpdump -i "$IFACE" -n -s 128 -w "$PCAP_DIR/cap-%Y%m%d-%H%M%S.pcap" -G "$ROTATE" -W 120 \
     'ip and not port 22' >/dev/null 2>&1 &
PIDS+=($!)

# --- L7: stream Istio JSON access logs (ingress = external L7 entry; frontend sidecar too) ----
echo "==> streaming Istio access logs -> $LOG_DIR"
( kubectl -n istio-system logs -f deploy/istio-ingressgateway --tail=0 >> "$LOG_DIR/ingress.log" 2>/dev/null ) & PIDS+=($!)
( kubectl -n default logs -f -l app=frontend -c istio-proxy --tail=0 --max-log-requests=20 >> "$LOG_DIR/frontend.log" 2>/dev/null ) & PIDS+=($!)

# --- the fused detector (foreground) ----------------------------------------------
FUSION_ARG=(); [[ -f "$FUSION" ]] && FUSION_ARG=(--fusion "$FUSION")
echo "==> starting fused detector (rule=$RULE, device=$DEVICE); Ctrl-C to stop. Alerts -> $ALERTS"
echo "    live dashboard feed -> $FEED  (run:  ./live_dashboard.py --feed $FEED )"
echo "    (launch attacks now:  ./attack_from_clab.sh --all )"
exec "$AI/.venv/bin/python" "$AI/live_detect_fused.py" --watch \
    "${FUSION_ARG[@]}" --rule "$RULE" \
    --model-l34 "$AI/model_l34.pt" --model-l7 "$AI/model_l7.pt" \
    --pcap-dir "$PCAP_DIR" --log-dir "$LOG_DIR" --argus "$ARGUS" \
    --device "$DEVICE" --alerts "$ALERTS" --feed "$FEED" --interval 15 --grace 10 --top 8

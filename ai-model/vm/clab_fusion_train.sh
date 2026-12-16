#!/usr/bin/env bash
# clab_fusion_train.sh — fit the fusion stacker from the labeled clab sessions (Phase B).
#
# Picks the newest non-empty session_val_* and session_test_* captured by clab_fusion_capture.sh,
# runs l7/fuse.py to compare OR / mean / stack and (via --save-fusion) pickle the fitted logistic
# stacker + thresholds into model_fused.pkl. capture_and_detect.sh then auto-serves it (it loads
# model_fused.pkl if present), so the live detector combines sub-threshold L3/4 + L7 instead of OR.
#
#   ./vm/clab_fusion_train.sh                       # uses newest val + test sessions
#   ./vm/clab_fusion_train.sh --val SESS --test SESS
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
AI="$(cd "$HERE/.." && pwd)"
PY="$AI/.venv/bin/python"
cd "$AI"

VAL=""; TEST=""; OUT="$AI/model_fused.pkl"; DEV=auto
while [[ $# -gt 0 ]]; do
    case "$1" in
        --val) VAL="$2"; shift 2 ;;
        --test) TEST="$2"; shift 2 ;;
        --out) OUT="$2"; shift 2 ;;
        --device) DEV="$2"; shift 2 ;;
        -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
done

pick() { local d; for d in $(ls -d "$AI"/$1 2>/dev/null | sort -r); do [[ -s "$d/dataset/netflows.csv" && -s "$d/dataset/requests.csv" ]] && { echo "$d"; return; }; done; }
[[ -n "$VAL" ]]  || VAL="$(pick 'session_val_*')"
[[ -n "$TEST" ]] || TEST="$(pick 'session_test_*')"
[[ -n "$VAL"  && -d "$VAL"  ]] || { echo "ERROR: no non-empty session_val_* (run: ./vm/clab_fusion_capture.sh --split val)"  >&2; exit 1; }
[[ -n "$TEST" && -d "$TEST" ]] || { echo "ERROR: no non-empty session_test_* (run: ./vm/clab_fusion_capture.sh --split test)" >&2; exit 1; }
[[ -f "$AI/model_l34.pt" && -f "$AI/model_l7.pt" ]] || { echo "ERROR: model_l34.pt / model_l7.pt missing in $AI." >&2; exit 1; }

echo "==> val=$(basename "$VAL")  test=$(basename "$TEST")"
"$PY" -W ignore "$AI/l7/fuse.py" --val-session "$VAL" --test-session "$TEST" \
    --model-l34 "$AI/model_l34.pt" --model-l7 "$AI/model_l7.pt" --device "$DEV" \
    --save-fusion "$OUT"

echo
if [[ -f "$OUT" ]]; then
    echo "==> saved $OUT"
    echo "    Serve it: ./vm/capture_and_detect.sh   (auto-loads model_fused.pkl -> fused score = trained stacker)"
    echo "    Metrics:  ab_results/fusion_metrics.md , ab_results/fusion_by_class.csv , ab_results/fusion.png"
else
    echo "ERROR: fuse.py did not produce $OUT" >&2; exit 1
fi

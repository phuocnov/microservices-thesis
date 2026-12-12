#!/usr/bin/env bash
# Method B (UNSW-NB15 L3/4 GAT) end to end, then the cross-tested A/B against method A (model.pt).
#   1. unsw/prepare_unsw.py   raw UNSW-NB15 CSVs -> unsw/data/{train,val,test}/netflows.csv  (skipped if present)
#   2. unsw/unsw_l34_gat.py   train B over --seeds, save best-val seed -> model_unsw.pt (+ explain figures)
#                             + flow-only MLP baseline and a --drop_strong (no TTL) variant -> model_unsw_nottl.pt
#   3. unsw/ab_compare.py     A vs B vs B' on BOTH test sets -> ab_results/
#   4. two_view_hetero_gat.py method A view comparison l34 / l7 / both (3 seeds) -> ab_results/views/
#   5. dashboard/build_dashboard_ab.py  everything above -> dashboard/index_ab.html (offline, open in a browser)
#
#   ./07_unsw_train_and_ab.sh                 # everything
#   ./07_unsw_train_and_ab.sh --ab-only       # reuse saved checkpoints, only redo the comparison (+ dashboard)
#   ./07_unsw_train_and_ab.sh --dashboard-only  # only rebuild dashboard/index_ab.html
#   ./07_unsw_train_and_ab.sh --skip-views    # do not retrain the method-A view comparison
#   ./07_unsw_train_and_ab.sh --seeds 0,1,2   # fewer seeds
#   ./07_unsw_train_and_ab.sh --cpu           # train on CPU (GPU OOM)
# Raw UNSW files go in unsw/raw/UNSW-NB15_{1..4}.csv (the 4 raw CSVs WITH IPs, not the train/test-set CSVs).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="$HERE/.venv/bin/python"
SEEDS="0,1,2,3,4"; AB_ONLY=0; DASH_ONLY=0; SKIP_VIEWS=0; DEV=auto
while [[ $# -gt 0 ]]; do
    case "$1" in
        --seeds) SEEDS="$2"; shift 2 ;;
        --ab-only) AB_ONLY=1; shift ;;
        --dashboard-only) DASH_ONLY=1; shift ;;
        --skip-views) SKIP_VIEWS=1; shift ;;
        --cpu) DEV=cpu; shift ;;
        -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
done
cd "$HERE"
mkdir -p ab_results/logs
if [[ $DASH_ONLY == 1 ]]; then "$PY" -W ignore dashboard/build_dashboard_ab.py; exit 0; fi
if [[ $AB_ONLY == 0 ]]; then
    [[ -s unsw/data/test/netflows.csv ]] || "$PY" unsw/prepare_unsw.py
    echo "==> B: UNSW L3/4 GAT";      "$PY" -W ignore unsw/unsw_l34_gat.py --seeds "$SEEDS" --device "$DEV" \
        --save model_unsw.pt --explain unsw/explain/l34 | tee ab_results/logs/train_unsw_l34.log
    echo "==> MLP baseline (UNSW)";   "$PY" -W ignore unsw/unsw_l34_gat.py --seeds "$SEEDS" --device "$DEV" \
        --views none | tee ab_results/logs/train_unsw_mlp.log
    echo "==> B': no-TTL variant";    "$PY" -W ignore unsw/unsw_l34_gat.py --seeds "$SEEDS" --device "$DEV" \
        --drop_strong --save model_unsw_nottl.pt | tee ab_results/logs/train_unsw_l34_nottl.log
fi
B2=(); [[ -s model_unsw_nottl.pt ]] && B2=(--model_b2 model_unsw_nottl.pt)
echo "==> A/B compare"; "$PY" -W ignore unsw/ab_compare.py "${B2[@]}" | tee ab_results/logs/ab_compare.log
if [[ $AB_ONLY == 0 && $SKIP_VIEWS == 0 ]]; then
    TR="$(ls -d session_train_*/ | sort | tail -1)dataset"; VA="$(ls -d session_val_*/ | sort | tail -1)dataset"; TE="$(ls -d session_test_*/ | sort | tail -1)dataset"
    for V in l34 l7 both; do
        echo "==> method A view: $V"
        "$PY" -u -W ignore two_view_hetero_gat.py --netflows "$TR/netflows.csv" --graphml "$TR/observed_services.graphml" \
            --val_netflows "$VA/netflows.csv" --test_netflows "$TE/netflows.csv" --max_normal 100000 --seeds 0,1,2 \
            --views "$V" --device "$DEV" --explain "ab_results/views/$V" | tee "ab_results/logs/train_cluster_$V.log"
    done
fi
echo "==> dashboard"; "$PY" -W ignore dashboard/build_dashboard_ab.py
echo "open: file://$HERE/dashboard/index_ab.html"

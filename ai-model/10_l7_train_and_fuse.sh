#!/usr/bin/env bash
# Method C (L7, CSIC-2010) + decoupled L3/4 (+) L7 late-fusion cross-view, end to end.
#
#   1. l7/prepare_csic.py      CSIC-2010 raw (l7/raw/) -> l7/data/{train,val,test}/requests_l7.csv  (skip if present)
#   2. l7/l7_payload_gat.py    train the L7 payload GAT on CSIC            -> model_l7.pt
#   3. two_view_hetero_gat.py  train the L3/4-only cluster model (--views l34) -> model_l34.pt  (skip if present)
#   4. l7/l7_payload_gat.py --score   cross-domain: the CSIC model on the cluster's own requests.csv
#   5. l7/fuse.py              (client, window) late fusion on the val + test sessions -> ab_results/fusion.*
#   6. l7/ab_compare_abc.py    A / B / C + fused summary table + figure   -> ab_results/abc_*
#   7. dashboard/build_dashboard_fusion.py   offline cross-view comparison -> dashboard/index_fusion.html
#
# CSIC-2010 is public (tic.itefi.csic.es) and user-placed under l7/raw/ (not auto-downloaded, same as unsw/raw/).
# Run from ai-model/.  Overridable: PY, DEV, SEEDS, EPOCHS.
set -euo pipefail
cd "$(dirname "$0")"
PY="${PY:-.venv/bin/python}"
DEV="${DEV:-auto}"
SEEDS="${SEEDS:-0,1,2}"
EPOCHS="${EPOCHS:-40}"
mkdir -p ab_results/logs

# newest sessions that actually have data (the empty VM-capture dir is skipped)
pick() { local d; for d in $(ls -d $1 2>/dev/null | sort -r); do [[ -s "${d}dataset/netflows.csv" ]] && { echo "${d%/}"; return; }; done; }
TR="$(pick 'session_train_*/')"; VA="$(pick 'session_val_*/')"; TE="$(pick 'session_test_*/')"
: "${TR:?no non-empty session_train_*}"; : "${VA:?no non-empty session_val_*}"; : "${TE:?no non-empty session_test_*}"
echo "sessions: train=$TR val=$VA test=$TE"

# 1. prepare CSIC
if [[ ! -s l7/data/train/requests_l7.csv ]]; then
    echo "==> [1/7] prepare CSIC-2010"
    "$PY" l7/prepare_csic.py | tee ab_results/logs/prepare_csic.log
else
    echo "==> [1/7] l7/data already present, skipping prepare"
fi

# 2. train C
echo "==> [2/7] train L7 payload GAT (CSIC) -> model_l7.pt"
"$PY" -W ignore l7/l7_payload_gat.py --seeds "$SEEDS" --epochs "$EPOCHS" --device "$DEV" \
    --save model_l7.pt | tee ab_results/logs/train_l7.log

# 3. ensure the L3/4-only cluster model
if [[ ! -s model_l34.pt ]]; then
    echo "==> [3/7] train L3/4-only cluster model -> model_l34.pt"
    "$PY" -u -W ignore two_view_hetero_gat.py \
        --netflows "$TR/dataset/netflows.csv" --graphml "$TR/dataset/observed_services.graphml" \
        --val_netflows "$VA/dataset/netflows.csv" --test_netflows "$TE/dataset/netflows.csv" \
        --max_normal 100000 --views l34 --seeds "$SEEDS" --device "$DEV" \
        --save model_l34.pt | tee ab_results/logs/train_cluster_l34.log
else
    echo "==> [3/7] model_l34.pt present, skipping"
fi

# 4. cross-domain sanity: CSIC model on the cluster's own requests
echo "==> [4/7] cross-domain: CSIC L7 model on $TE/dataset/requests.csv"
"$PY" -W ignore l7/l7_payload_gat.py --score "$TE/dataset/requests.csv" --load model_l7.pt \
    --device "$DEV" | tee ab_results/logs/l7_crossdomain.log

# 5. late fusion
echo "==> [5/7] late fusion on val=$VA test=$TE"
"$PY" -W ignore l7/fuse.py --val-session "$VA" --test-session "$TE" \
    --model-l34 model_l34.pt --model-l7 model_l7.pt --device "$DEV" | tee ab_results/logs/fuse.log

# 6. A/B/C + fused table
echo "==> [6/7] A/B/C comparison"
"$PY" -W ignore l7/ab_compare_abc.py --test-session "$TE" --val-session "$VA" \
    --device "$DEV" | tee ab_results/logs/ab_compare_abc.log

# 7. dashboards (offline HTML): the dedicated fusion page + the main dashboard's folded-in cross-view section
echo "==> [7/7] dashboards -> dashboard/index_fusion.html + dashboard/index.html"
"$PY" -W ignore dashboard/build_dashboard_fusion.py | tee ab_results/logs/dashboard_fusion.log
"$PY" -W ignore dashboard/build_dashboard.py | tee ab_results/logs/dashboard_main.log || true

echo "done. see ab_results/fusion.* , ab_results/abc_* , dashboard/index_fusion.html , ab_results/logs/"

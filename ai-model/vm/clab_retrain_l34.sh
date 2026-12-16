#!/usr/bin/env bash
# clab_retrain_l34.sh — retrain the L3/4 model on the cluster's OWN (clab) netflows (Phase B).
#
# The shipped model_l34.pt was trained on the old minikube cluster; its flow-feature distribution does
# not transfer to the multi-VM clab cluster (clab floods are tiny 1-2 packet flows over the libvirt
# bridge) so it scores clab floods ~0 (L3/4 F1≈0). This retrains two_view_hetero_gat (--views l34) on the
# labeled clab sessions, backing up the original to model_l34_minikube.pt and writing the new one to
# model_l34.pt (so fuse.py + capture_and_detect.sh pick it up with no other change).
#
# Needs session_train_* + session_val_* + session_test_* from clab_fusion_capture.sh. After this, re-fit
# the stacker:  ./vm/clab_fusion_train.sh   then serve:  ./vm/capture_and_detect.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
AI="$(cd "$HERE/.." && pwd)"
PY="$AI/.venv/bin/python"
cd "$AI"

TRAIN=""; VAL=""; TEST=""; DEV=auto; SEEDS=0,1,2; MAXN=100000; OUT="$AI/model_l34.pt"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --train) TRAIN="$2"; shift 2 ;;
        --val) VAL="$2"; shift 2 ;;
        --test) TEST="$2"; shift 2 ;;
        --seeds) SEEDS="$2"; shift 2 ;;
        --max-normal) MAXN="$2"; shift 2 ;;
        --device) DEV="$2"; shift 2 ;;
        --out) OUT="$2"; shift 2 ;;
        -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
done

pick() { local d; for d in $(ls -d "$AI"/$1 2>/dev/null | sort -r); do [[ -s "$d/dataset/netflows.csv" ]] && { echo "$d"; return; }; done; }
[[ -n "$TRAIN" ]] || TRAIN="$(pick 'session_train_*')"
[[ -n "$VAL" ]]   || VAL="$(pick 'session_val_*')"
[[ -n "$TEST" ]]  || TEST="$(pick 'session_test_*')"
for v in TRAIN VAL TEST; do
    d="${!v}"
    [[ -n "$d" && -s "$d/dataset/netflows.csv" ]] || { echo "ERROR: no non-empty session_${v,,}_* (capture it: ./vm/clab_fusion_capture.sh --split ${v,,})" >&2; exit 1; }
done
GRAPHML="$TRAIN/dataset/observed_services.graphml"
[[ -f "$GRAPHML" ]] || { echo "ERROR: $GRAPHML missing (build_dataset should have written it)." >&2; exit 1; }

echo "==> retrain L3/4 on clab:"
echo "    train=$(basename "$TRAIN")  val=$(basename "$VAL")  test=$(basename "$TEST")  seeds=$SEEDS"

# back up the minikube model once, so the cross-domain original is never lost
if [[ "$OUT" == "$AI/model_l34.pt" && -f "$AI/model_l34.pt" && ! -f "$AI/model_l34_minikube.pt" ]]; then
    cp -a "$AI/model_l34.pt" "$AI/model_l34_minikube.pt"
    echo "    backed up original -> model_l34_minikube.pt"
fi

"$PY" -u -W ignore "$AI/two_view_hetero_gat.py" \
    --netflows "$TRAIN/dataset/netflows.csv" --graphml "$GRAPHML" \
    --val_netflows "$VAL/dataset/netflows.csv" --test_netflows "$TEST/dataset/netflows.csv" \
    --max_normal "$MAXN" --views l34 --seeds "$SEEDS" --device "$DEV" --save "$OUT"

echo
echo "==> saved L3/4 model -> $OUT"
echo "    Next: ./vm/clab_fusion_train.sh   (re-fit the stacker with the clab L3/4 model)"
echo "          ./vm/capture_and_detect.sh  (serve)"
echo "    (original minikube model kept at model_l34_minikube.pt)"

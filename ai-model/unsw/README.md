# Method B: L3/4 GAT on UNSW-NB15, and A/B against the captured-data model

This fork adds a second detector next to the original one:

| | **A: captured-data model** (original) | **B: UNSW-NB15 model** (this folder) |
|---|---|---|
| training data | attacks you ran against your own Online Boutique + Istio cluster (`session_train_*`) | public UNSW-NB15 raw captures (2.54M flows, 9 attack families) |
| views | L3/4 (Argus flows to hosts) **+** L7 (observed service graph) | **L3/4 only** (UNSW has no microservice / L7 data) |
| model | `two_view_hetero_gat.py` → `model.pt` | `unsw/unsw_l34_gat.py` → `model_unsw.pt` |
| graph | flow↔host and flow↔service↔service, fused by per-flow attention | flow↔host, 2 GATv2 rounds |

Both use the same BiGAT layer, training recipe (AdamW, warmup + cosine, grad clip, sqrt inverse-frequency
weights, epoch picked on val AUC, threshold tuned on val) and the same 20 Argus features + proto/state.
That is what makes the cross-test possible: UNSW-NB15 was produced by Argus, as was the cluster `netflows.csv`.

## Files

| file | what |
|---|---|
| `prepare_unsw.py` | raw `raw/UNSW-NB15_{1..4}.csv` → `data/{train,val,test}/netflows.csv` in the cluster schema (blocked temporal split 6/2/2, every class in every split) |
| `unsw_l34_gat.py` | method B: featuriser, `L34HostGAT`, training, checkpoint, `score_netflows_unsw()` |
| `ab_compare.py` | scores A and B (and optional B′) on **both** test sets → `../ab_results/` |
| `../07_unsw_train_and_ab.sh` | one command for all of it |

## Run

```
cd ai-model
./07_unsw_train_and_ab.sh            # prepare (once) -> train B, MLP baseline, B' (no TTL) -> A/B figures
./07_unsw_train_and_ab.sh --ab-only  # only redo the comparison from saved checkpoints
```

Defaults: `--max_normal 100000 --max_per_class 20000` per split. Those caps keep the full-batch graph inside
the 4 GB Quadro T2000; on the uncapped graph it runs out of memory. Use `--cpu` if you have a smaller GPU.

## Outputs (`ai-model/ab_results/`)

- `metrics.csv`, `metrics.md`: F1 / precision / recall / FPR / ROC-AUC / PR-AUC per model × test set
- `metrics_bar.png`: the same numbers as grouped bars
- `roc_{cluster,unsw}.png`, `pr_{cluster,unsw}.png`: curves with each model's operating point
- `detection_by_class_{cluster,unsw}.png`: per-attack alert rate, models side by side
- `score_hist_grid.png`, `confusion_grid.png`: score separation and confusion per model × test set
- `cross_domain_auc.png`: ROC-AUC heatmap, training domain × test domain
- `feature_shift.png`: why cross-domain fails (TTL, sizes, rates differ between the two networks)
- `explain/<A|B|B2>_<cluster|unsw>/`: the original project's figure set (`detection_by_class`, `score_hist`,
  `score_by_class`, plus the L3/4-vs-L7 attention plots for A)
- `logs/`: training and comparison logs (per-seed results, mean ± std)
- `../unsw/explain/l34/`: B's own test-set figures from training

## Honesty notes for the thesis

- **B has no L7 view.** UNSW-NB15 is a packet capture of a traditional network, not a microservice
  deployment, so "does L7 topology help?" can only be asked of A. The A/B is about *where the training data
  comes from* (public benchmark vs your own system), with the architecture held as close as possible.
- **Domain shift is the headline cross-test result.** UNSW source TTLs are mostly 31 / 254 / 60 / 62, while practically every in-cluster
  packet here has TTL 64. Packet sizes, rates, attack tools and topology also differ. A model trained on one
  network does not transfer to the other. `cross_domain_auc.png` and `feature_shift.png` show this. Off-diagonal
  AUC near or below 0.5 is a finding, not a bug.
- `sttl`/`dttl` are a well-known UNSW-NB15 giveaway. B′ (`--drop_strong`) is trained without them to show
  how much B depends on them.
- Both test sets are capped the same way (100k normal, ≤20k per attack class), so rates are at the capped
  base rate, not the raw ~88% (UNSW) / ~60% (cluster) normal share.

## Dashboard (for the defense)

`dashboard/index.html` is a single offline file (plotly.js inlined, about 6 MB) that presents **only the current
approach**, the L3/4 GAT on UNSW-NB15: data and split, model, test results (ROC/PR, confusion, score separation),
per-family detection, ablations (MLP, no TTL), conclusions, and an appendix with every PNG for this model. Each section
has collapsible **presenter notes** with talking points filled in from the live numbers.

The older A/B cross-test dashboard (captured-data model vs UNSW model) is still available:
`.venv/bin/python dashboard/build_dashboard_ab.py` → `dashboard/index_ab.html`.
Rebuild it after any re-run:

```
./07_unsw_train_and_ab.sh --dashboard-only      # or: .venv/bin/python dashboard/build_dashboard.py
xdg-open dashboard/index.html
```

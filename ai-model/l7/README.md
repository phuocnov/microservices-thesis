# Method C — an independent L7 GAT (CSIC-2010) + decoupled L3/4 ⊕ L7 late fusion

Method A (`../model.pt`) already fuses an L3/4 host view and an L7 service view *inside one network*, but
its L7 view is weak: a flow is attached to a service node only by its **destination port**, and the
service nodes carry only a learned embedding over a **frozen topology** — the real HTTP content the
cluster captures (`requests.csv`: method/path/status/bytes) never reaches the model.

Method C is the L7 analogue of method B (`../unsw/`, the L3/4 GAT on UNSW-NB15): a **separate** GAT
trained on an **external web-attack benchmark**, then **late-fused** with a clean L3/4-only cluster model
(`../model_l34.pt`, just `two_view_hetero_gat.py --views l34`). It gives the thesis a genuinely
independent L7 source and a decoupled "L3/4 ⊕ L7" cross-view detector to contrast with method A's
in-network fusion.

```
 A      two-view (L3/4+L7) GAT, cluster            model.pt        flow-level
 A-l34  L3/4-only GAT, cluster                     model_l34.pt    flow-level     } the fusion's two
 C      L7 payload GAT, CSIC-2010                  model_l7.pt     request-level  } independent halves
 fused  logistic stack over (client, window)       (A-l34, C)       bucket-level
```

## The model (`l7_payload_gat.py`)

The request line *is* the graph (the "payload/URI-as-graph" idea — Payload-Level GAT, ICCS 2023; PWAGAT),
so no microservice topology is needed and the model transfers across domains:

- **nodes:** `method` · path segments · query keys · query values · a `<REQ>` readout hub
- **features:** token-type one-hot + char-class stats (len, digit/alpha/upper/special/non-ascii ratios,
  Shannon entropy) + a **hashing-trick** embedding of the token string (fixed vocab ⇒ cross-domain OOV
  tokens still embed)
- **edges:** sequential chain along the request line + hub ↔ every token
- **encoder:** the same `BiGAT` (GATv2 + residual) as methods A/B, read out at the `<REQ>` node → 2 classes
- val-F1-tuned threshold, `l7_payload_gat_v1` checkpoint — same self-contained contract as the UNSW model

## Shared, leak-free request schema

Both CSIC and the cluster reduce to: **`method, path, query, n_bytes, label`**.

- **`user_agent` is deliberately NOT a feature** — it is the cluster's attack-label oracle
  (`build_dataset.py` `label_row` matches `match_ua` substrings), so using it would leak the label.
- **Request bodies exist only in CSIC** — Envoy access logs don't record bodies, so cluster-side only the
  URL path + query content is visible. The cluster's own `injection`/`fuzzing` attacks put payloads in the
  path/query, so they remain detectable; body-only CSIC attacks (much SQLi) do not surface cluster-side.
  CSIC POST bodies are folded into `query` during ingest so their payload tokens still train the model.

## Honesty caveats (report these)

- **Cross-domain transfer is modest, and that is the finding.** CSIC is a different web app, so the CSIC
  model's in-domain F1 ≫ its cross-domain F1 on the cluster. The value is not C alone but the **fusion
  lift**: the logistic stack recalibrates at the (client, window) level and beats either single view.
- **Complementary coverage** is the point: C catches content attacks (injection/fuzzing), the L3/4 view
  catches volumetric ones (floods/scan); the per-class table (`ab_results/fusion_by_class.csv`) shows it.
- **Fusion is score-level at (client-IP, time-window)**, not an exact per-flow row join — `requests.csv`
  and `netflows.csv` are independent captures with mismatched keys/time (netflows' `daddr` is often
  kube-DNS `127.0.0.11`). This mirrors `unsw/ab_compare.py`'s score-level cross-test.

## Run it

CSIC-2010 is public (https://www.tic.itefi.csic.es/dataset/) and **user-placed** under `l7/raw/` (not
auto-downloaded, same policy as `unsw/raw/`). Either layout works: the v1 raw-request text files
(`normalTrafficTraining.txt`, `normalTrafficTest.txt`, `anomalousTrafficTest.txt`) or a v2 `*.csv`.

```bash
# from ai-model/, with the venv
./10_l7_train_and_fuse.sh                 # prepare → train C → ensure model_l34 → cross-domain → fuse → A/B/C

# or step by step
.venv/bin/python l7/prepare_csic.py                                  # l7/raw/ -> l7/data/{train,val,test}/
.venv/bin/python l7/l7_payload_gat.py --seeds 0,1,2 --save model_l7.pt
.venv/bin/python l7/l7_payload_gat.py --score session_test_*/dataset/requests.csv   # cross-domain sanity
.venv/bin/python l7/fuse.py --val-session session_val_* --test-session session_test_*
.venv/bin/python l7/ab_compare_abc.py
```

Outputs land in `../ab_results/`: `fusion_metrics.{csv,md}`, `fusion_by_class.csv`, `fusion.png`,
`abc_metrics.{csv,md}`, `abc_auc.png`.

## Files

| file | role |
|---|---|
| `prepare_csic.py` | CSIC-2010 raw (v1 text or v2 csv) → shared-schema `requests_l7.csv` splits |
| `l7_payload_gat.py` | the L7 payload GAT (`L7PayloadGAT`), training, `score_requests_l7`, checkpoint |
| `fuse.py` | (client, window) late fusion: OR / mean / **logistic stack**; metrics + figure |
| `ab_compare_abc.py` | A / B / C + fused summary table and figure (extends `../unsw/ab_compare.py`) |
| `raw/` | **user-placed** CSIC-2010 files (not committed) |
| `data/` | generated `requests_l7.csv` splits (not committed) |

"""
A/B/C comparison with the decoupled cross-view fusion, extending unsw/ab_compare.py to L7.

  A      two-view (L3/4+L7) GAT, cluster               model.pt         flow-level, cluster netflows
  A-l34  L3/4-only GAT, cluster                        model_l34.pt     flow-level, cluster netflows
  B      L3/4-only GAT, UNSW-NB15 (cross-domain)       model_unsw.pt    flow-level, cluster netflows
  C      L7 payload GAT, CSIC-2010                      model_l7.pt      request-level (in-domain CSIC
                                                                         + cross-domain cluster requests)
  fused  decoupled L3/4 (+) L7, logistic stack          (A-l34, C)        (client, window) buckets

Granularities differ (flows vs requests vs buckets), so each row carries a `level` column instead of
being forced onto one heatmap. The point of the table is: C alone transfers imperfectly across domains
(in-domain CSIC >> cross-domain cluster), but fusing its complementary content signal with the L3/4 view
lifts bucket-level detection over either single view.

Usage (from ai-model/):
  .venv/bin/python l7/ab_compare_abc.py                 # auto-finds all checkpoints + newest sessions
"""
import argparse, glob, os, sys
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
AI = os.path.dirname(HERE)
for p in (AI, HERE, os.path.join(AI, 'unsw')):
    sys.path.insert(0, p)
import two_view_hetero_gat as tv                     # noqa: E402
import l7_payload_gat as lp                          # noqa: E402
import fuse as fz                                    # noqa: E402
try:
    import unsw_l34_gat as ub                        # noqa: E402
except Exception:
    ub = None


def _m(y, p, alert, level):
    m = fz.metrics(np.asarray(y).astype(int), None if p is None else np.asarray(p, float),
                   np.asarray(alert).astype(int))
    m['level'] = level
    return m


def main():
    sess = sorted(glob.glob(os.path.join(AI, 'session_*', 'dataset', 'netflows.csv')))
    sess = [os.path.dirname(os.path.dirname(p)) for p in sess]
    tests = [s for s in sess if 'session_test' in s]
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('--model-a', default=os.path.join(AI, 'model.pt'))
    ap.add_argument('--model-a-l34', default=os.path.join(AI, 'model_l34.pt'))
    ap.add_argument('--model-b', default=os.path.join(AI, 'model_unsw.pt'))
    ap.add_argument('--model-l7', default=os.path.join(AI, 'model_l7.pt'))
    ap.add_argument('--val-session', default=next((s for s in sess if 'session_val' in s), None))
    ap.add_argument('--test-session', default=tests[-1] if tests else None)
    ap.add_argument('--csic-test', default=os.path.join(HERE, 'data', 'test', 'requests_l7.csv'))
    ap.add_argument('--max-normal', type=int, default=100000)
    ap.add_argument('--max-per-class', type=int, default=20000)
    ap.add_argument('--device', default='cpu', help="cpu | cuda | auto")
    ap.add_argument('--out', default=os.path.join(AI, 'ab_results'))
    a = ap.parse_args()
    if a.device == 'auto':
        import torch
        a.device = 'cuda' if torch.cuda.is_available() else 'cpu'
    assert a.test_session, 'no session_test_* found'
    os.makedirs(a.out, exist_ok=True)
    nf, rq = fz._req(a.test_session)
    rows = []

    # --- flow-level models on the cluster netflows test (capped so base rates match) ------------
    cap = os.path.join(a.out, 'tmp', 'abc_cluster.csv')
    if ub is not None:
        os.makedirs(os.path.dirname(cap), exist_ok=True)
        ub.read_flows(nf, tv.CAP_NUM, a.max_normal, a.max_per_class).to_csv(cap, index=False)
        nf_scored = cap
    else:
        nf_scored = nf
    flow = []
    if os.path.exists(a.model_a):
        flow.append(('A: cluster 2-view', a.model_a, tv))
    if os.path.exists(a.model_a_l34):
        flow.append(('A-l34: cluster L3/4', a.model_a_l34, tv))
    if ub is not None and os.path.exists(a.model_b):
        flow.append(('B: UNSW L3/4 (cross-domain)', a.model_b, ub))
    for name, path, mod in flow:
        ck = mod.load_checkpoint(path)
        out = (mod.score_netflows(ck, nf_scored, device=a.device) if mod is tv
               else mod.score_netflows_unsw(ck, nf_scored, device=a.device))
        y = (out['label'].astype(str).str.lower() != 'normal').astype(int).values
        rows.append((name, _m(y, out['p_attack'].values, out['is_alert'].values, 'flow/cluster')))

    # --- C: L7 payload GAT, in-domain CSIC + cross-domain cluster requests ----------------------
    if os.path.exists(a.model_l7):
        ck7 = lp.load_checkpoint(a.model_l7)
        if os.path.exists(a.csic_test):
            o = lp.score_requests_l7(ck7, a.csic_test, device=a.device)
            y = (o['label'].astype(str).str.lower() != 'normal').astype(int).values
            rows.append(('C: CSIC L7 (in-domain)', _m(y, o['p_attack'].values, o['is_alert'].values,
                                                       'request/CSIC')))
        o = lp.score_requests_l7(ck7, rq, device=a.device)
        y = (o['label'].astype(str).str.lower() != 'normal').astype(int).values
        rows.append(('C: CSIC L7 (cross-domain cluster)',
                     _m(y, o['p_attack'].values, o['is_alert'].values, 'request/cluster')))

    # --- fused bucket-level (reuses fuse.py) -----------------------------------------------------
    if os.path.exists(a.model_a_l34) and os.path.exists(a.model_l7) and a.val_session:
        ck34, ck7 = tv.load_checkpoint(a.model_a_l34), lp.load_checkpoint(a.model_l7)
        tb = {}
        for role, s in (('val', a.val_session), ('test', a.test_session)):
            l34, l7 = fz.score_session(s, ck34, ck7, a.device, 0)
            tb[role] = fz.build_table(l34, l7, 60.0)
        rows.append(('A-l34 only (buckets)', _m(tb['test']['y'], tb['test']['p_l34_max'],
                                                 tb['test']['alert_l34'], 'bucket')))
        rows.append(('C only (buckets)', _m(tb['test']['y'], tb['test']['p_l7_max'],
                                             tb['test']['alert_l7'], 'bucket')))
        fused, _ = fz.fuse(tb['val'], tb['test'])
        m, p, al = fused['stack']; m['level'] = 'bucket'
        rows.append(('fused: L3/4 (+) L7 stack', m))

    # --- emit ------------------------------------------------------------------------------------
    print(f'\n{"model":<34}{"level":<16}{"F1":>7}{"prec":>7}{"recall":>7}{"FPR":>7}{"AUC":>8}')
    print('-' * 95)
    md = ['| model | level | F1 | precision | recall | FPR | ROC-AUC |',
          '|---|---|---|---|---|---|---|']
    for name, m in rows:
        print(f'{name:<34}{m["level"]:<16}{m["f1"]:>7.4f}{m["precision"]:>7.4f}{m["recall"]:>7.4f}'
              f'{m["fpr"]:>7.4f}{m["roc_auc"]:>8.4f}')
        md.append(f'| {name} | {m["level"]} | {m["f1"]:.4f} | {m["precision"]:.4f} | {m["recall"]:.4f} | '
                  f'{m["fpr"]:.4f} | {m["roc_auc"]:.4f} |')
    pd.DataFrame([dict(model=n, **m) for n, m in rows]).to_csv(
        os.path.join(a.out, 'abc_metrics.csv'), index=False)
    with open(os.path.join(a.out, 'abc_metrics.md'), 'w') as f:
        f.write('\n'.join(md) + '\n')

    _figure(rows, a.out)
    print(f'\nwrote {a.out}/abc_metrics.(csv|md), abc_auc.png')


def _figure(rows, out):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.rcParams.update({'axes.spines.top': False, 'axes.spines.right': False, 'font.size': 9})
    names = [n for n, _ in rows]
    f1 = [m['f1'] for _, m in rows]
    auc = [0 if np.isnan(m['roc_auc']) else m['roc_auc'] for _, m in rows]
    xs = np.arange(len(names)); w = 0.38
    fig, ax = plt.subplots(figsize=(max(8, 1.1 * len(names)), 4.8))
    ax.bar(xs - w / 2, f1, w, color='#257de0', label='F1')
    ax.bar(xs + w / 2, auc, w, color='#00b894', label='ROC-AUC')
    for x, v in zip(xs - w / 2, f1):
        ax.text(x, v + 0.01, f'{v:.2f}', ha='center', fontsize=7)
    ax.set_xticks(xs, names, rotation=35, ha='right'); ax.set_ylim(0, 1.08)
    ax.set_title('A / B / C and fused cross-view (see level column for granularity)')
    ax.legend()
    fig.tight_layout()
    fig.savefig(os.path.join(out, 'abc_auc.png'), dpi=160)
    plt.close(fig)


if __name__ == '__main__':
    main()

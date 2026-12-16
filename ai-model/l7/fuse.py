"""
Decoupled L3/4 (+) L7 late-fusion cross-view detector.

Two independently-trained single-view models score the same captured session:
  * L3/4 : two_view_hetero_gat.py with --views l34  (model_l34.pt) over netflows.csv
  * L7   : l7_payload_gat.py trained on CSIC-2010    (model_l7.pt)  over requests.csv  (cross-domain)

Their per-flow / per-request scores are aligned at the (client-IP, time-window) level - NOT an exact
per-row join, because requests.csv and netflows.csv are independent captures with mismatched keys/time
(netflows' daddr is often kube-DNS 127.0.0.11). For each (client, window) bucket each view contributes
p_max / p_mean / alert; a bucket is ground-truth attack if any row in it (either view) is labelled attack.

Three fusion rules are compared against each single view:
  OR     alert if either view alerts                       (no tunable score)
  mean   mean of the present views' p_max, val-F1 threshold
  stack  logistic regression on [p_l34_max,p_l34_mean,p_l7_max,p_l7_mean,has_l34,has_l7],
         fit on the val session, val-F1 threshold            (primary)

The val session fits the stacker + thresholds; the test session is reported. Shows the complementary
split: L7 catches content attacks (injection/fuzzing), L3/4 catches volumetric ones (floods/scan).

Usage (from ai-model/):
  .venv/bin/python l7/fuse.py \
      --val-session  session_val_20261114T235225Z \
      --test-session session_test_20261115T000720Z
"""
import argparse, glob, os, sys
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, confusion_matrix, roc_auc_score

HERE = os.path.dirname(os.path.abspath(__file__))
AI = os.path.dirname(HERE)
sys.path.insert(0, AI); sys.path.insert(0, HERE)
import two_view_hetero_gat as tv                     # noqa: E402
import l7_payload_gat as lp                          # noqa: E402
from two_view_hetero_gat import _best_f1_threshold   # noqa: E402

FEATS = ['p_l34_max', 'p_l34_mean', 'p_l7_max', 'p_l7_mean', 'has_l34', 'has_l7']


def metrics(y, p, alert):
    """Same definition as unsw/ab_compare.metrics (P/R/F1/FPR/AUC/PR-AUC + confusion counts)."""
    tn, fp, fn, tp = confusion_matrix(y, alert, labels=[0, 1]).ravel()
    prec = tp / max(tp + fp, 1); rec = tp / max(tp + fn, 1)
    one = len(set(y.tolist())) < 2
    return dict(precision=prec, recall=rec, f1=2 * prec * rec / max(prec + rec, 1e-12),
                fpr=fp / max(fp + tn, 1),
                roc_auc=float('nan') if (one or p is None) else roc_auc_score(y, p),
                pr_auc=float('nan') if (one or p is None) else average_precision_score(y, p),
                tp=int(tp), fp=int(fp), tn=int(tn), fn=int(fn))


def _bucket(df, client_col, t_epoch, window):
    """Per (client, window) aggregate of one view: p_max, p_mean, alert, atk(ground truth), n."""
    b = pd.DataFrame({'client': df[client_col].astype(str),
                      'win': (np.asarray(t_epoch, float) // window).astype('int64'),
                      'p': df['p_attack'].astype(float).values,
                      'alert': df['is_alert'].astype(int).values,
                      'label': df['label'].astype(str).values})
    b['atk'] = (b['label'].str.lower() != 'normal').astype(int)
    g = b.groupby(['client', 'win'])
    out = g.agg(p_max=('p', 'max'), p_mean=('p', 'mean'), alert=('alert', 'max'),
                atk=('atk', 'max'), n=('p', 'size')).reset_index()
    return out, b[['client', 'win', 'label', 'atk']]


def build_table(l34, l7, window):
    """Merge the two views into one (client, window) table with the fusion feature columns + y + label."""
    a34, lab34 = _bucket(l34, 'saddr', pd.to_numeric(l34['stime'], errors='coerce').fillna(0), window)
    tt = pd.to_datetime(l7['ts'], utc=True, errors='coerce').astype('int64').to_numpy() / 1e9
    a7, lab7 = _bucket(l7, 'caller_ip', tt, window)
    m = a34.merge(a7, on=['client', 'win'], how='outer', suffixes=('_l34', '_l7'))
    for c, src in (('p_l34_max', 'p_max_l34'), ('p_l34_mean', 'p_mean_l34'),
                   ('p_l7_max', 'p_max_l7'), ('p_l7_mean', 'p_mean_l7')):
        m[c] = m[src].fillna(0.0)
    m['has_l34'] = m['p_max_l34'].notna().astype(float)
    m['has_l7'] = m['p_max_l7'].notna().astype(float)
    m['alert_l34'] = m['alert_l34'].fillna(0).astype(int)
    m['alert_l7'] = m['alert_l7'].fillna(0).astype(int)
    m['y'] = (m[['atk_l34', 'atk_l7']].fillna(0).max(1) > 0).astype(int)
    # attack-class per bucket: most frequent non-normal label across both views
    labs = pd.concat([lab34, lab7], ignore_index=True)
    labs = labs[labs['atk'] == 1]
    if len(labs):
        top = (labs.groupby(['client', 'win'])['label']
               .agg(lambda s: s.value_counts().index[0]).rename('attack_class').reset_index())
        m = m.merge(top, on=['client', 'win'], how='left')
    else:
        m['attack_class'] = np.nan
    m['attack_class'] = m['attack_class'].fillna('normal')
    return m


def single(tbl, pcol, alertcol):
    return metrics(tbl['y'].values, tbl[pcol].values, tbl[alertcol].values.astype(int))


def fuse(valt, testt):
    """Return {rule: (metrics_dict, test_scores_or_None, test_alert)} for OR / mean / stack."""
    res = {}
    # OR
    al = ((testt['alert_l34'] + testt['alert_l7']) > 0).astype(int).values
    res['OR'] = (metrics(testt['y'].values, None, al), None, al)
    # mean of present views' p_max
    def mean_p(t):
        s = t['p_l34_max'] * t['has_l34'] + t['p_l7_max'] * t['has_l7']
        return (s / np.clip(t['has_l34'] + t['has_l7'], 1, None)).values
    pv, pt = mean_p(valt), mean_p(testt)
    thr, _ = _best_f1_threshold(valt['y'].values, pv)
    res['mean'] = (metrics(testt['y'].values, pt, (pt > thr).astype(int)), pt, (pt > thr).astype(int))
    # logistic stack
    clf = LogisticRegression(max_iter=1000, class_weight='balanced')
    clf.fit(valt[FEATS].values, valt['y'].values)
    pv, pt = clf.predict_proba(valt[FEATS].values)[:, 1], clf.predict_proba(testt[FEATS].values)[:, 1]
    thr, _ = _best_f1_threshold(valt['y'].values, pv)
    res['stack'] = (metrics(testt['y'].values, pt, (pt > thr).astype(int)), pt, (pt > thr).astype(int))
    return res, clf, thr


def save_fusion(path, clf, stack_thr, window, ck34, ck7, model_l34, model_l7):
    """Pickle the fitted stacker + everything needed to serve it live (see live_detect_fused.py):
    the logistic model, its FEATS order, the stack decision threshold, the fusion window, the two
    single-view thresholds, and the paths of the two checkpoints the features come from."""
    import joblib
    joblib.dump(dict(clf=clf, feats=list(FEATS), stack_thr=float(stack_thr), window=float(window),
                     thr_l34=float(ck34['threshold']), thr_l7=float(ck7['threshold']),
                     model_l34=os.path.abspath(model_l34), model_l7=os.path.abspath(model_l7),
                     schema='l34(+)l7 logistic-stack v1'), path)
    print(f'saved fused model -> {path} '
          f'(feats={list(FEATS)}, stack_thr={stack_thr:.4f}, window={window:g}s)')


def _req(session):
    for sub in (os.path.join(session, 'dataset'), session):
        n, r = os.path.join(sub, 'netflows.csv'), os.path.join(sub, 'requests.csv')
        if os.path.exists(n) and os.path.exists(r):
            return n, r
    sys.exit(f'{session}: need dataset/netflows.csv and dataset/requests.csv')


def score_session(session, ck34, ck7, dev, l7_max_normal):
    nf, rq = _req(session)
    l34 = tv.score_netflows(ck34, nf, device=dev)
    l7 = lp.score_requests_l7(ck7, rq, device=dev, max_normal=l7_max_normal)
    if 'ts' not in l7:
        sys.exit(f'{rq}: no ts column (needed to window L7 requests)')
    if 'caller_ip' not in l7:
        l7['caller_ip'] = l7.get('caller_service', 'client')
    return l34, l7


def main():
    sess = sorted(glob.glob(os.path.join(AI, 'session_*', 'dataset', 'netflows.csv')))
    sess = [os.path.dirname(os.path.dirname(p)) for p in sess]
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('--val-session', default=next((s for s in sess if 'session_val' in s), None))
    ap.add_argument('--test-session', default=next((s for s in sess if 'session_test' in s), None))
    ap.add_argument('--model-l34', default=os.path.join(AI, 'model_l34.pt'))
    ap.add_argument('--model-l7', default=os.path.join(AI, 'model_l7.pt'))
    ap.add_argument('--window', type=float, default=60.0, help='fusion time-bucket seconds')
    ap.add_argument('--l7-max-normal', type=int, default=0, help='cap normal requests when scoring L7 (0=all)')
    ap.add_argument('--device', default='auto', choices=['auto', 'cpu', 'cuda'])
    ap.add_argument('--out', default=os.path.join(AI, 'ab_results'))
    ap.add_argument('--save-fusion', metavar='FILE',
                    help='pickle the fitted stacker + thresholds for live serving (live_detect_fused.py)')
    a = ap.parse_args()
    import torch
    dev = 'cuda' if a.device == 'cuda' or (a.device == 'auto' and torch.cuda.is_available()) else 'cpu'
    for p in (a.val_session, a.test_session, a.model_l34, a.model_l7):
        assert p and os.path.exists(p), f'missing: {p}'
    os.makedirs(a.out, exist_ok=True)
    ck34, ck7 = tv.load_checkpoint(a.model_l34), lp.load_checkpoint(a.model_l7)
    print(f'device {dev} | window {a.window:g}s | L3/4 thr {ck34["threshold"]:.3f} | L7 thr {ck7["threshold"]:.3f}')

    tbls = {}
    for role, s in (('val', a.val_session), ('test', a.test_session)):
        l34, l7 = score_session(s, ck34, ck7, dev, a.l7_max_normal)
        tbls[role] = build_table(l34, l7, a.window)
        t = tbls[role]
        print(f'  {role:<4} {os.path.basename(s)}: {len(t):,} buckets | {int(t["y"].sum())} attack | '
              f'L3/4 rows {len(l34):,} | L7 rows {len(l7):,}')
    valt, testt = tbls['val'], tbls['test']

    rows = []
    rows.append(('L3/4 only', single(testt, 'p_l34_max', 'alert_l34')))
    rows.append(('L7 only (CSIC, cross-domain)', single(testt, 'p_l7_max', 'alert_l7')))
    fused, clf, stack_thr = fuse(valt, testt)
    for rule in ('OR', 'mean', 'stack'):
        rows.append((f'fused: {rule}', fused[rule][0]))
    if a.save_fusion:
        save_fusion(a.save_fusion, clf, stack_thr, a.window, ck34, ck7, a.model_l34, a.model_l7)

    print('\n=== (client, %gs-window) bucket-level detection on the test session ===' % a.window)
    hdr = f'{"model":<30} {"F1":>7} {"prec":>7} {"recall":>7} {"FPR":>7} {"ROC-AUC":>8}'
    print(hdr); print('-' * len(hdr))
    md = ['| model | F1 | precision | recall | FPR | ROC-AUC |', '|---|---|---|---|---|---|']
    for name, m in rows:
        print(f'{name:<30} {m["f1"]:>7.4f} {m["precision"]:>7.4f} {m["recall"]:>7.4f} '
              f'{m["fpr"]:>7.4f} {m["roc_auc"]:>8.4f}')
        md.append(f'| {name} | {m["f1"]:.4f} | {m["precision"]:.4f} | {m["recall"]:.4f} | '
                  f'{m["fpr"]:.4f} | {m["roc_auc"]:.4f} |')
    with open(os.path.join(a.out, 'fusion_metrics.md'), 'w') as f:
        f.write('\n'.join(md) + '\n')
    pd.DataFrame([dict(model=n, **m) for n, m in rows]).to_csv(
        os.path.join(a.out, 'fusion_metrics.csv'), index=False)

    # per-bucket scores for the dashboard (interactive ROC / score separation without re-scoring)
    buckets = testt[['client', 'win', 'y', 'attack_class', 'p_l34_max', 'p_l7_max',
                     'alert_l34', 'alert_l7', 'has_l34', 'has_l7']].copy()
    buckets['p_fused_stack'] = fused['stack'][1]
    buckets['alert_fused_stack'] = fused['stack'][2]
    buckets['p_fused_mean'] = fused['mean'][1]
    buckets.to_csv(os.path.join(a.out, 'fusion_buckets.csv'), index=False)

    # per-attack-class detection by the stacked detector (shows the complementary split)
    testt = testt.copy(); testt['fused_alert'] = fused['stack'][2]
    atk = testt[testt['y'] == 1]
    print('\nper-attack-class detection (fused stack), test buckets:')
    cls_rows = []
    for cl, g in atk.groupby('attack_class'):
        det = g['fused_alert'].mean()
        l7cov = g['has_l7'].mean(); l34cov = g['has_l34'].mean()
        print(f'    {cl:<16} detected {det:.2f}  (n={len(g)}, L3/4-cov {l34cov:.2f}, L7-cov {l7cov:.2f})')
        cls_rows.append(dict(attack_class=cl, n=len(g), detected=det, l34_cov=l34cov, l7_cov=l7cov))
    pd.DataFrame(cls_rows).to_csv(os.path.join(a.out, 'fusion_by_class.csv'), index=False)

    _figure(rows, testt, fused, a.out, a.window)
    print(f'\nwrote {a.out}/fusion_metrics.(csv|md), fusion_by_class.csv, fusion.png')


def _figure(rows, testt, fused, out, window):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.rcParams.update({'axes.spines.top': False, 'axes.spines.right': False, 'font.size': 9})
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.6))
    names = [n for n, _ in rows]; f1 = [m['f1'] for _, m in rows]; rec = [m['recall'] for _, m in rows]
    xs = np.arange(len(names)); w = 0.38
    ax1.bar(xs - w / 2, f1, w, color='#257de0', label='F1')
    ax1.bar(xs + w / 2, rec, w, color='#00b894', label='recall')
    for x, v in zip(xs - w / 2, f1):
        ax1.text(x, v + 0.01, f'{v:.2f}', ha='center', fontsize=7)
    ax1.set_xticks(xs, names, rotation=30, ha='right'); ax1.set_ylim(0, 1.08)
    ax1.set_title('L3/4 (+) L7 fusion vs single views (test buckets)'); ax1.legend()
    atk = testt[testt['y'] == 1]
    if len(atk):
        cl = atk.groupby('attack_class')['fused_alert'].mean().sort_values()
        ax2.barh(np.arange(len(cl)), cl.values, color='#f47230')
        for i, v in enumerate(cl.values):
            ax2.text(min(v + 0.01, 0.95), i, f'{v:.2f}', va='center', fontsize=7)
        ax2.set_yticks(np.arange(len(cl)), cl.index)
        ax2.set_xlim(0, 1.05); ax2.set_title('fused (stack) detection per attack class')
    fig.suptitle(f'Decoupled cross-view late fusion  ({window:g}s windows)', fontsize=11)
    fig.tight_layout()
    fig.savefig(os.path.join(out, 'fusion.png'), dpi=160)
    plt.close(fig)


if __name__ == '__main__':
    main()

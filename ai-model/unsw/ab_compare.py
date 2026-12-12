"""
A/B comparison, cross-tested:

  A  = the two-view (L3/4 + L7) GAT trained on attacks captured from the Online Boutique cluster
       (ai-model/model.pt, from two_view_hetero_gat.py --save)
  B  = the L3/4-only GAT trained on UNSW-NB15 (model_unsw.pt, from unsw/unsw_l34_gat.py --save)
  B' = optional second B checkpoint (e.g. trained with --drop_strong), passed with --model_b2

Every model scores the SAME flows of both test sets (cluster test session + UNSW test split), each
with its own saved featuriser and its own val-tuned threshold. Both test sets are capped the same
way (--max_normal / --max_per_class) so the base rates are comparable.

Outputs (ab_results/):
  metrics.csv / metrics.md              precision, recall, F1, FPR, ROC-AUC, PR-AUC per model x test set
  metrics_bar.png                       those metrics as grouped bars, one panel per test set
  roc_<set>.png, pr_<set>.png           curves per model, operating point marked
  detection_by_class_<set>.png          alert rate per original label, models side by side
  score_hist_grid.png                   score separation, models x test sets
  confusion_grid.png                    row-normalised confusion matrices, models x test sets
  cross_domain_auc.png                  ROC-AUC heatmap: model (training domain) x test domain
  feature_shift.png                     UNSW vs cluster distribution of key L3/4 features
  explain/<model>_<set>/                the old project's per-run figures (write_explain) for each pair

Usage (from ai-model/):
  .venv/bin/python unsw/ab_compare.py                     # auto-finds model.pt, model_unsw.pt, newest test session
  .venv/bin/python unsw/ab_compare.py --model_b2 model_unsw_nottl.pt
"""
import argparse, glob, os, sys
import numpy as np
import pandas as pd
from sklearn.metrics import (average_precision_score, confusion_matrix, precision_recall_curve,
                             roc_auc_score, roc_curve)

HERE = os.path.dirname(os.path.abspath(__file__))
AI = os.path.dirname(HERE)
sys.path.insert(0, HERE); sys.path.insert(0, AI)
import two_view_hetero_gat as tv                     # noqa: E402  method A
import unsw_l34_gat as ub                            # noqa: E402  method B

import matplotlib                                    # noqa: E402
matplotlib.use('Agg')
import matplotlib.pyplot as plt                      # noqa: E402

# categorical slots 1-3 of the validated reference palette (all-pairs safe for 3 series)
MODEL_COLORS = ['#257de0', '#f47230', '#00b894']
C_NORM, C_ATK = '#999999', '#e76f51'               # same normal/attack pair as the old explain figures
TEXT2 = '#666666'
SET_TITLE = {'cluster': 'Cluster test (Online Boutique capture)', 'unsw': 'UNSW-NB15 test split'}

plt.rcParams.update({'axes.spines.top': False, 'axes.spines.right': False, 'axes.edgecolor': '#bbbbbb',
                     'axes.labelcolor': '#333333', 'xtick.color': TEXT2, 'ytick.color': TEXT2,
                     'axes.grid': True, 'grid.color': '#eeeeee', 'grid.linewidth': 0.8,
                     'axes.axisbelow': True, 'font.size': 9, 'axes.titlesize': 10, 'legend.frameon': False})


def capped_copy(src, dst, max_normal, max_per_class):
    """Write a capped, time-sorted copy of a test netflows.csv so every model scores identical rows."""
    df = ub.read_flows(src, tv.CAP_NUM, max_normal, max_per_class)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    df.to_csv(dst, index=False)
    return df


def score_a(ckpt, path, dev):
    out = tv.score_netflows(ckpt, path, device=dev)
    return out


def score_b(ckpt, path, dev):
    return ub.score_netflows_unsw(ckpt, path, device=dev)


def metrics(y, p, alert):
    tn, fp, fn, tp = confusion_matrix(y, alert, labels=[0, 1]).ravel()
    prec = tp / max(tp + fp, 1); rec = tp / max(tp + fn, 1)
    return dict(precision=prec, recall=rec, f1=2 * prec * rec / max(prec + rec, 1e-12),
                fpr=fp / max(fp + tn, 1), roc_auc=roc_auc_score(y, p), pr_auc=average_precision_score(y, p),
                tp=int(tp), fp=int(fp), tn=int(tn), fn=int(fn))


def save(fig, out, name):
    fig.tight_layout()
    fig.savefig(os.path.join(out, name), dpi=160)
    plt.close(fig)
    print(f'  wrote {name}')


def main():
    sessions = sorted(glob.glob(os.path.join(AI, 'session_test_*', 'dataset', 'netflows.csv')))
    ap = argparse.ArgumentParser()
    ap.add_argument('--model_a', default=os.path.join(AI, 'model.pt'))
    ap.add_argument('--model_b', default=os.path.join(AI, 'model_unsw.pt'))
    ap.add_argument('--model_b2', help='optional second UNSW checkpoint (e.g. --drop_strong)')
    ap.add_argument('--cluster_test', default=sessions[-1] if sessions else None)
    ap.add_argument('--unsw_test', default=os.path.join(HERE, 'data', 'test', 'netflows.csv'))
    ap.add_argument('--max_normal', type=int, default=100000)
    ap.add_argument('--max_per_class', type=int, default=20000)
    ap.add_argument('--out', default=os.path.join(AI, 'ab_results'))
    ap.add_argument('--device', default='cpu', help='scoring is a single forward pass; cpu avoids GPU OOM')
    a = ap.parse_args()
    assert a.cluster_test and os.path.exists(a.cluster_test), 'no cluster test netflows.csv found'
    os.makedirs(a.out, exist_ok=True)

    models = [('A: cluster 2-view GAT', 'A', tv.load_checkpoint(a.model_a), score_a),
              ('B: UNSW L3/4 GAT', 'B', ub.load_checkpoint(a.model_b), score_b)]
    if a.model_b2:
        ck = ub.load_checkpoint(a.model_b2)
        tag = 'no TTL' if ck['feat'].get('drop_strong') else os.path.basename(a.model_b2)
        models.append((f"B': UNSW L3/4 GAT ({tag})", 'B2', ck, score_b))
    for name, _, ck, _ in models:
        print(f'{name}: threshold {ck["threshold"]:.3f}, val score {ck["val_score"]:.4f}')

    # ---- identical, capped test sets --------------------------------------------------
    sets = {}
    for key, src in (('cluster', a.cluster_test), ('unsw', a.unsw_test)):
        dst = os.path.join(a.out, 'tmp', f'{key}_test.csv')
        df = capped_copy(src, dst, a.max_normal, a.max_per_class)
        print(f'{key} test: {len(df):,} flows ({(df["label"] != "normal").mean():.3f} attack) <- {src}')
        sets[key] = dst

    # ---- score everything -------------------------------------------------------------
    res, rows = {}, []
    for name, short, ck, fn in models:
        for key, path in sets.items():
            out = fn(ck, path, a.device).reset_index(drop=True)
            y = (out['label'].astype(str).str.lower() != 'normal').astype(int).values
            m = metrics(y, out['p_attack'].values, out['is_alert'].values.astype(int))
            res[(short, key)] = (out, y)
            rows.append(dict(model=name, test_set=key, n=len(out), threshold=ck['threshold'], **m))
            print(f'  {name:<32} on {key:<7}: F1 {m["f1"]:.4f}  P {m["precision"]:.4f}  R {m["recall"]:.4f}  '
                  f'FPR {m["fpr"]:.4f}  ROC-AUC {m["roc_auc"]:.4f}  PR-AUC {m["pr_auc"]:.4f}')
            beta = out[['beta_l34', 'beta_l7']].values if 'beta_l34' in out else None
            tv.write_explain(os.path.join(a.out, 'explain', f'{short}_{key}'), out, np.arange(len(out)), y,
                             out['p_attack'].values, out['is_alert'].values.astype(int), beta,
                             ['Normal', 'Attack'], view=f'{short} on {key}')
    mt = pd.DataFrame(rows)
    mt.to_csv(os.path.join(a.out, 'metrics.csv'), index=False)
    with open(os.path.join(a.out, 'metrics.md'), 'w') as f:
        f.write('| model | test set | F1 | precision | recall | FPR | ROC-AUC | PR-AUC |\n|---|---|---|---|---|---|---|---|\n')
        for r in rows:
            f.write(f'| {r["model"]} | {r["test_set"]} | {r["f1"]:.4f} | {r["precision"]:.4f} | {r["recall"]:.4f} | '
                    f'{r["fpr"]:.4f} | {r["roc_auc"]:.4f} | {r["pr_auc"]:.4f} |\n')

    print('\nfigures:')
    names = [m[0] for m in models]; shorts = [m[1] for m in models]
    col = dict(zip(shorts, MODEL_COLORS))
    keys = list(sets)

    # 1) metric bars
    mets = [('f1', 'F1'), ('precision', 'Precision'), ('recall', 'Recall'), ('roc_auc', 'ROC-AUC'),
            ('pr_auc', 'PR-AUC'), ('fpr', 'FPR\n(lower = better)')]
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.8), sharey=True)
    w = 0.8 / len(models)
    for ax, key in zip(axes, keys):
        for i, (name, short) in enumerate(zip(names, shorts)):
            r = mt[(mt.model == name) & (mt.test_set == key)].iloc[0]
            xs = np.arange(len(mets)) + (i - (len(models) - 1) / 2) * w
            vals = [r[m] for m, _ in mets]
            ax.bar(xs, vals, w * 0.92, color=col[short], label=name)
            for x, v in zip(xs, vals):
                ax.text(x, v + 0.015, f'{v:.2f}', ha='center', fontsize=6.5, color='#333333')
        ax.set_xticks(range(len(mets)), [l for _, l in mets])
        ax.set_ylim(0, 1.1); ax.set_title(SET_TITLE[key]); ax.grid(axis='x', visible=False)
    axes[0].set_ylabel('score')
    fig.suptitle('A/B: detection metrics at each model\'s val-tuned threshold', fontsize=11)
    h, l = axes[0].get_legend_handles_labels()
    fig.legend(h, l, loc='upper center', bbox_to_anchor=(0.5, 0.93), ncol=len(models), fontsize=8.5)
    fig.tight_layout(rect=(0, 0, 1, 0.88))
    fig.savefig(os.path.join(a.out, 'metrics_bar.png'), dpi=160); plt.close(fig); print('  wrote metrics_bar.png')

    # 2) ROC + PR curves
    for key in keys:
        for kind in ('roc', 'pr'):
            fig, ax = plt.subplots(figsize=(5.2, 4.6))
            for name, short in zip(names, shorts):
                out, y = res[(short, key)]
                p = out['p_attack'].values; al = out['is_alert'].values
                if kind == 'roc':
                    fx, fy, _ = roc_curve(y, p); auc = roc_auc_score(y, p)
                    ox, oy = al[y == 0].mean(), al[y == 1].mean()
                    lab = f'{name} (AUC {auc:.3f})'
                else:
                    fy, fx, _ = precision_recall_curve(y, p); auc = average_precision_score(y, p)
                    ox, oy = al[y == 1].mean(), (y[al] == 1).mean() if al.any() else 0
                    lab = f'{name} (AP {auc:.3f})'
                ax.plot(fx, fy, color=col[short], lw=2, label=lab)
                ax.plot(ox, oy, 'o', ms=8, color=col[short], mec='white', mew=2)
            if kind == 'roc':
                ax.plot([0, 1], [0, 1], ls='--', lw=1, color='#bbbbbb')
                ax.set_xlabel('false positive rate'); ax.set_ylabel('true positive rate')
            else:
                base = res[(shorts[0], key)][1].mean()
                ax.axhline(base, ls='--', lw=1, color='#bbbbbb')
                ax.set_xlabel('recall'); ax.set_ylabel('precision')
            ax.set_xlim(0, 1); ax.set_ylim(0, 1.02)
            ax.set_title(f'{kind.upper()} - {SET_TITLE[key]}\n(dot = operating point at saved threshold)')
            ax.legend(loc='lower right' if kind == 'roc' else 'lower left', fontsize=7.5)
            save(fig, a.out, f'{kind}_{key}.png')

    # 3) per-class detection, models side by side
    for key in keys:
        labs = sorted(res[(shorts[0], key)][0]['label'].astype(str).unique(),
                      key=lambda l: (l.lower() != 'normal', l))
        fig, ax = plt.subplots(figsize=(8.5, 0.5 * len(labs) * len(models) / 2 + 1.8))
        h = 0.8 / len(models)
        for i, (name, short) in enumerate(zip(names, shorts)):
            out = res[(short, key)][0]
            rate = out.groupby(out['label'].astype(str))['is_alert'].mean().reindex(labs).fillna(0)
            ys = np.arange(len(labs)) + (i - (len(models) - 1) / 2) * h
            ax.barh(ys, rate.values, h * 0.92, color=col[short], label=name)
            for yv, v in zip(ys, rate.values):
                ax.text(min(v + 0.01, 0.97), yv, f'{v:.2f}', va='center', fontsize=6.5, color='#333333')
        n = res[(shorts[0], key)][0]['label'].astype(str).value_counts()
        ax.set_yticks(range(len(labs)), [f'{l} (n={n[l]:,})' for l in labs]); ax.invert_yaxis()
        ax.set_xlim(0, 1.05); ax.grid(axis='y', visible=False)
        ax.set_xlabel('alert rate  (detection for attacks / false alarm for normal)')
        ax.set_title(f'Per-class alert rate - {SET_TITLE[key]}')
        ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.07), ncol=len(models), fontsize=7.5)
        save(fig, a.out, f'detection_by_class_{key}.png')

    # 4) score separation grid
    fig, axes = plt.subplots(len(models), 2, figsize=(10, 2.6 * len(models)), squeeze=False)
    bins = np.linspace(0, 1, 41)
    for i, (name, short) in enumerate(zip(names, shorts)):
        for j, key in enumerate(keys):
            ax = axes[i, j]; out, y = res[(short, key)]
            p = out['p_attack'].values
            ax.hist(p[y == 0], bins=bins, color=C_NORM, alpha=.65, label='true normal')
            ax.hist(p[y == 1], bins=bins, color=C_ATK, alpha=.65, label='true attack')
            ax.axvline(models[i][2]['threshold'], color='#333333', ls='--', lw=1)
            ax.set_yscale('log'); ax.set_title(f'{name} on {key}', fontsize=9)
            if i == len(models) - 1: ax.set_xlabel('p_attack')
            if j == 0: ax.set_ylabel('flows (log)')
    axes[0, 0].legend(fontsize=7.5)
    fig.suptitle('Score separation (dashed = decision threshold)', fontsize=11)
    save(fig, a.out, 'score_hist_grid.png')

    # 5) confusion matrices
    fig, axes = plt.subplots(len(models), 2, figsize=(7.5, 3.1 * len(models)), squeeze=False)
    for i, (name, short) in enumerate(zip(names, shorts)):
        for j, key in enumerate(keys):
            ax = axes[i, j]; out, y = res[(short, key)]
            cm = confusion_matrix(y, out['is_alert'].values.astype(int), labels=[0, 1])
            cmn = cm / cm.sum(1, keepdims=True).clip(min=1)
            ax.imshow(cmn, cmap='Blues', vmin=0, vmax=1)
            for (r, c), v in np.ndenumerate(cm):
                ax.text(c, r, f'{cmn[r, c]:.2f}\n({v:,})', ha='center', va='center', fontsize=8,
                        color='white' if cmn[r, c] > .6 else '#191919')
            ax.set_xticks([0, 1], ['Normal', 'Attack']); ax.set_yticks([0, 1], ['Normal', 'Attack'])
            ax.set_xlabel('predicted'); ax.set_ylabel('true'); ax.grid(False)
            ax.set_title(f'{name}\non {key}', fontsize=8.5)
    save(fig, a.out, 'confusion_grid.png')

    # 6) cross-domain AUC heatmap
    M = np.array([[mt[(mt.model == n) & (mt.test_set == k)]['roc_auc'].iloc[0] for k in keys] for n in names])
    fig, ax = plt.subplots(figsize=(6, 0.9 * len(models) + 1.4))
    ax.imshow(M, cmap='Blues', vmin=0, vmax=1, aspect='auto')
    for (r, c), v in np.ndenumerate(M):
        ax.text(c, r, f'{v:.3f}', ha='center', va='center', fontsize=10, color='white' if v > .8 else '#191919')
    ax.set_xticks(range(len(keys)), [f'test: {k}' for k in keys]); ax.set_yticks(range(len(names)), names)
    ax.grid(False); ax.set_title('ROC-AUC: training domain (rows) x test domain (cols)\n0.5 = chance; < 0.5 = scores inverted')
    save(fig, a.out, 'cross_domain_auc.png')

    # 7) feature shift between the two domains
    feats = ['sttl', 'dttl', 'dur', 'sbytes', 'smeansz', 'sload']
    dfs = {k: pd.read_csv(p, usecols=feats + ['label'], low_memory=False) for k, p in sets.items()}
    fig, axes = plt.subplots(2, 3, figsize=(11, 5.6))
    for ax, ft in zip(axes.ravel(), feats):
        for k, c in zip(keys, ['#257de0', '#f47230']):
            v = np.log1p(pd.to_numeric(dfs[k][ft], errors='coerce').fillna(0).clip(lower=0))
            ax.hist(v, bins=50, color=c, alpha=.55, density=True, label=f'{k}')
        ax.set_title(f'log1p({ft})'); ax.set_yticks([])
    axes[0, 0].legend(fontsize=8)
    fig.suptitle('Domain shift: L3/4 feature distributions, cluster vs UNSW-NB15 test flows', fontsize=11)
    save(fig, a.out, 'feature_shift.png')
    print(f'\nmetrics -> {a.out}/metrics.csv, {a.out}/metrics.md')


if __name__ == '__main__':
    main()

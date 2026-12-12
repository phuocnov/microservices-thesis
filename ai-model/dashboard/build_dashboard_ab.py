"""
Build the offline thesis dashboard: ai-model/dashboard/index.html

Reads ONLY existing outputs (never retrains):
  ab_results/metrics.csv, ab_results/explain/*/explanations.csv     A/B cross-test (unsw/ab_compare.py)
  ab_results/logs/train_unsw_*.log                                   method-B seed results
  session_test_*/explain/{l34,l7,both}/explanations.csv              method-A view comparison (06 run)
  session_*/dataset/netflows.csv, unsw/data/*/netflows.csv           class makeup per split
  ab_results/tmp/{cluster,unsw}_test.csv                             feature-shift histograms
  model.pt, model_unsw*.pt                                           thresholds / val scores
  every PNG produced by the pipeline                                 appendix gallery

Charts are Plotly with plotly.js INLINED, so the file works with no network (defense room).

  .venv/bin/python dashboard/build_dashboard.py            # -> dashboard/index_ab.html (old A/B version)
"""
import base64, glob, html, json, os, re, sys, datetime
import numpy as np
import pandas as pd
from sklearn.metrics import (average_precision_score, confusion_matrix, precision_recall_curve,
                             roc_auc_score, roc_curve)

HERE = os.path.dirname(os.path.abspath(__file__))
AI = os.path.dirname(HERE)
sys.path.insert(0, AI); sys.path.insert(0, os.path.join(AI, 'unsw'))
import two_view_hetero_gat as tv     # noqa: E402
import unsw_l34_gat as ub            # noqa: E402
from plotly.offline import get_plotlyjs   # noqa: E402

AB = os.path.join(AI, 'ab_results')
SESSION_TEST = sorted(glob.glob(os.path.join(AI, 'session_test_*')))[-1]
MODELS = [('A', 'A: cluster 2-view GAT'), ('B', 'B: UNSW L3/4 GAT'), ('B2', "B': UNSW L3/4 GAT (no TTL)")]
SETS = [('cluster', 'Cluster test (Online Boutique)'), ('unsw', 'UNSW-NB15 test')]


# ----------------------------------------------------------------------------- helpers
def clean(o):
    """JSON-safe: numpy -> python, NaN -> None."""
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return clean(o.tolist())
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(o) else round(float(o), 6)
    if isinstance(o, np.integer):
        return int(o)
    return o


def thin(*arrs, n=300):
    k = len(arrs[0])
    if k <= n:
        return [np.asarray(a) for a in arrs]
    idx = np.unique(np.linspace(0, k - 1, n).astype(int))
    return [np.asarray(a)[idx] for a in arrs]


def evaluate(df):
    """df with label, p_attack, is_alert -> metrics + curves + hist + per-class + confusion."""
    y = (df['label'].astype(str).str.lower() != 'normal').astype(int).values
    p = df['p_attack'].astype(float).values
    al = df['is_alert'].astype(str).str.lower().isin(['true', '1']).values.astype(int)
    tn, fp, fn, tp = confusion_matrix(y, al, labels=[0, 1]).ravel()
    prec, rec = tp / max(tp + fp, 1), tp / max(tp + fn, 1)
    two = len(set(y)) > 1
    m = dict(f1=2 * prec * rec / max(prec + rec, 1e-12), precision=prec, recall=rec, fpr=fp / max(fp + tn, 1),
             roc_auc=roc_auc_score(y, p) if two else None, pr_auc=average_precision_score(y, p) if two else None,
             n=len(y), attack_rate=y.mean())
    fx, fy, _ = roc_curve(y, p); fx, fy = thin(fx, fy)
    pr_p, pr_r, _ = precision_recall_curve(y, p); pr_r, pr_p = thin(pr_r, pr_p)
    bins = np.linspace(0, 1, 41)
    lab = df['label'].astype(str)
    per = df.assign(_a=al).groupby(lab)['_a'].agg(['mean', 'size'])
    return dict(m=m, roc=dict(x=fx, y=fy), pr=dict(x=pr_r, y=pr_p),
                op=dict(fpr=m['fpr'], tpr=m['recall'], prec=m['precision']),
                hist=dict(edges=bins, normal=np.histogram(p[y == 0], bins)[0], attack=np.histogram(p[y == 1], bins)[0]),
                per_class={k: dict(rate=r['mean'], n=int(r['size'])) for k, r in per.iterrows()},
                cm=[[int(tn), int(fp)], [int(fn), int(tp)]])


def label_counts(path):
    return pd.read_csv(path, usecols=['label'])['label'].fillna('normal').astype(str).str.strip().value_counts().to_dict()


def parse_seed_log(path):
    if not os.path.exists(path):
        return None
    txt = open(path).read()
    seeds = [dict(seed=int(s), f1=float(f), auc=float(a)) for s, f, a in
             re.findall(r'seed (\d+): test F1 ([\d.]+) \| AUC ([\d.]+)', txt)]
    if not seeds:
        return None
    f1, auc = np.array([s['f1'] for s in seeds]), np.array([s['auc'] for s in seeds])
    return dict(seeds=seeds, f1_mean=f1.mean(), f1_std=f1.std(), auc_mean=auc.mean(), auc_std=auc.std())


def img64(path):
    return 'data:image/png;base64,' + base64.b64encode(open(path, 'rb').read()).decode()


# ----------------------------------------------------------------------------- collect
def collect():
    D = {'generated': datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}
    print('checkpoints'); ck = {}
    for short, f, loader in (('A', 'model.pt', tv.load_checkpoint), ('B', 'model_unsw.pt', ub.load_checkpoint),
                             ('B2', 'model_unsw_nottl.pt', ub.load_checkpoint)):
        p = os.path.join(AI, f)
        if os.path.exists(p):
            c = loader(p)
            ck[short] = dict(file=f, threshold=c['threshold'], val=c['val_score'], seed=c['best_seed'],
                             n_feat=len(c['feat']['num']), views=c.get('views'))
    D['ckpt'] = ck

    print('dataset makeup')
    D['data'] = {'cluster': {}, 'unsw': {}}
    for split in ('train', 'val', 'test'):
        s = sorted(glob.glob(os.path.join(AI, f'session_{split}_*', 'dataset', 'netflows.csv')))
        if s:
            D['data']['cluster'][split] = label_counts(s[-1])
        u = os.path.join(AI, 'unsw', 'data', split, 'netflows.csv')
        if os.path.exists(u):
            D['data']['unsw'][split] = label_counts(u)

    print('method A views')
    D['views'] = {}
    fresh = os.path.exists(os.path.join(AB, 'views', 'both', 'explanations.csv'))
    D['views_src'] = ('re-run in this fork with the current code (seed 0 shown; mean ± sd over seeds in the table)'
                      if fresh else 'the earlier 06_build_and_compare.sh run (seed 0, uncapped test session)')
    D['view_seeds'] = {v: parse_seed_log(os.path.join(AB, 'logs', f'train_cluster_{v}.log')) for v in ('l34', 'l7', 'both')}
    for v in ('l34', 'l7', 'both'):
        p = (os.path.join(AB, 'views', v, 'explanations.csv') if fresh
             else os.path.join(SESSION_TEST, 'explain', v, 'explanations.csv'))
        if not os.path.exists(p):
            continue
        df = pd.read_csv(p, low_memory=False)
        r = evaluate(df)
        if v == 'both' and 'beta_l7' in df:
            al = df[df['is_alert'].astype(str).str.lower().isin(['true', '1'])]
            box = {}
            for lab, g in al.groupby(al['label'].astype(str)):
                q = np.quantile(g['beta_l7'], [.05, .25, .5, .75, .95])
                box[lab] = dict(q=q, n=len(g))
            r['beta_box'] = box
            r['dominant'] = (al['beta_l7'] > 0.5).mean() if len(al) else None
            r['beta_hist'] = dict(edges=np.linspace(0, 1, 41),
                                  alert=np.histogram(al['beta_l7'], np.linspace(0, 1, 41))[0],
                                  other=np.histogram(df.loc[~df.index.isin(al.index), 'beta_l7'], np.linspace(0, 1, 41))[0])
        D['views'][v] = r

    print('method B seeds')
    D['seeds'] = {k: parse_seed_log(os.path.join(AB, 'logs', f'train_unsw_{k}.log')) for k in ('l34', 'mlp', 'l34_nottl')}

    print('A/B cross-test')
    D['ab'] = {}
    for short, _ in MODELS:
        for key, _ in SETS:
            p = os.path.join(AB, 'explain', f'{short}_{key}', 'explanations.csv')
            if os.path.exists(p):
                D['ab'][f'{short}_{key}'] = evaluate(pd.read_csv(p, low_memory=False))

    print('feature shift')
    feats = tv.CAP_NUM
    sh = {}
    dfs = {k: pd.read_csv(os.path.join(AB, 'tmp', f'{k}_test.csv'), usecols=feats, low_memory=False) for k, _ in SETS}
    for f in feats:
        vals = {k: np.log1p(pd.to_numeric(d[f], errors='coerce').fillna(0).clip(lower=0).values) for k, d in dfs.items()}
        hi = max(float(v.max()) for v in vals.values()) or 1.0
        edges = np.linspace(0, hi, 51)
        sh[f] = dict(edges=edges, **{k: np.histogram(v, edges)[0] / max(len(v), 1) for k, v in vals.items()})
    D['shift'] = sh
    D['ttl'] = {k: pd.to_numeric(d['sttl'], errors='coerce').fillna(-1).astype(int).value_counts(normalize=True)
                .head(5).to_dict() for k, d in dfs.items()}
    D['ab_n'] = {k: len(d) for k, d in dfs.items()}

    print('images')
    gal = []
    groups = [('A/B cross-test', sorted(glob.glob(os.path.join(AB, '*.png')))),
              ('Method A views on cluster test (re-run in this fork)', sorted(glob.glob(os.path.join(AB, 'views', '*', '*.png')))),
              ('Method A views on cluster test (original 06 run)', sorted(glob.glob(os.path.join(SESSION_TEST, 'explain', '*', '*.png')))),
              ('Method B training (UNSW test)', sorted(glob.glob(os.path.join(AI, 'unsw', 'explain', '*', '*.png')))),
              ('Per model x test set (old-style figures)', sorted(glob.glob(os.path.join(AB, 'explain', '*', '*.png'))))]
    for g, files in groups:
        gal.append(dict(group=g, items=[dict(name=os.path.relpath(f, AI), src=img64(f)) for f in files]))
    return D, gal


# ----------------------------------------------------------------------------- page
def fmt(x, d=3):
    return '–' if x is None else f'{x:.{d}f}'


def build_html(D, gal):
    ab, sd, vw = D['ab'], D['seeds'], D['views']
    g = lambda k, m: (ab.get(k) or {}).get('m', {}).get(m)
    A_c_auc, A_c_f1, B_u_auc, B_u_f1 = g('A_cluster', 'roc_auc'), g('A_cluster', 'f1'), g('B_unsw', 'roc_auc'), g('B_unsw', 'f1')
    cross = [x for x in (g('A_unsw', 'roc_auc'), g('B_cluster', 'roc_auc'), g('B2_cluster', 'roc_auc')) if x is not None]
    ntest = sum(D['ab_n'].values())
    v_auc = {v: vw[v]['m']['roc_auc'] for v in vw}
    v_f1 = {v: vw[v]['m']['f1'] for v in vw}
    dom = vw.get('both', {}).get('dominant')
    s_l34, s_mlp, s_nt = sd.get('l34') or {}, sd.get('mlp') or {}, sd.get('l34_nottl') or {}
    ttl_c = ', '.join(f'{k} ({v:.0%})' for k, v in D['ttl']['cluster'].items())
    ttl_u = ', '.join(f'{k} ({v:.0%})' for k, v in D['ttl']['unsw'].items())
    n_cl_atk = len([k for k in D['data']['cluster'].get('test', {}) if k != 'normal'])
    n_un_atk = len([k for k in D['data']['unsw'].get('test', {}) if k != 'normal'])

    def notes(*items):
        return ('<details class="notes"><summary>Presenter notes</summary><ul>' +
                ''.join(f'<li>{i}</li>' for i in items) + '</ul></details>')

    kpis = [('A in-domain', f'AUC {fmt(A_c_auc)}', f'F1 {fmt(A_c_f1)} · cluster test'),
            ('B in-domain', f'AUC {fmt(B_u_auc)}', f'F1 {fmt(B_u_f1)} · UNSW test'),
            ('Best cross-domain', f'AUC {fmt(max(cross) if cross else None)}', 'F1 0.000 in every cross pair'),
            ('Test flows scored', f'{ntest:,}', f'{n_cl_atk} cluster + {n_un_atk} UNSW attack types')]
    kpi_html = ''.join(f'<div class="kpi"><div class="kl">{a}</div><div class="kv">{b}</div><div class="ks">{c}</div></div>'
                       for a, b, c in kpis)

    ab_rows = ''
    for short, name in MODELS:
        for key, sname in SETS:
            r = ab.get(f'{short}_{key}')
            if not r:
                continue
            m = r['m']; same = (short == 'A') == (key == 'cluster')
            ab_rows += (f'<tr class="{"in" if same else "x"}"><td><span class="sw s{short}"></span>{html.escape(name)}</td>'
                        f'<td>{sname}</td><td>{"in-domain" if same else "cross-domain"}</td>' +
                        ''.join(f'<td class="num">{fmt(m[k])}</td>' for k in ('f1', 'precision', 'recall', 'fpr', 'roc_auc', 'pr_auc')) + '</tr>')
    vs = D.get('view_seeds', {})
    ms = lambda v, k: (f'{fmt(vs[v][k + "_mean"])} ± {fmt(vs[v][k + "_std"])}' if vs.get(v) else '–')
    view_rows = ''.join(
        f'<tr><td>{ {"l34": "L3/4 only", "l7": "L7 only", "both": "L3/4 + L7 (fused)"}[v]}</td>' +
        ''.join(f'<td class="num">{fmt(vw[v]["m"][k])}</td>' for k in ('f1', 'precision', 'recall', 'fpr', 'roc_auc', 'pr_auc')) +
        f'<td class="num">{ms(v, "f1")}</td><td class="num">{ms(v, "auc")}</td></tr>'
        for v in ('l34', 'l7', 'both') if v in vw)
    seed_rows = ''.join(
        f'<tr><td>{n}</td><td class="num">{fmt(s.get("f1_mean"), 4)} ± {fmt(s.get("f1_std"), 4)}</td>'
        f'<td class="num">{fmt(s.get("auc_mean"), 4)} ± {fmt(s.get("auc_std"), 4)}</td><td class="num">{len(s.get("seeds", []))}</td></tr>'
        for n, s in (('GAT, L3/4 host graph (B)', s_l34), ('MLP, flow features only (baseline)', s_mlp),
                     ("GAT without sttl/dttl (B')", s_nt)) if s)
    ck_rows = ''.join(f'<tr><td><span class="sw s{k}"></span>{k}</td><td><code>{c["file"]}</code></td><td class="num">{fmt(c["threshold"])}</td>'
                      f'<td class="num">{fmt(c["val"], 4)}</td><td class="num">{c["seed"]}</td><td class="num">{c["n_feat"]}</td></tr>'
                      for k, c in D['ckpt'].items())

    gallery = ''.join(
        f'<h3>{html.escape(grp["group"])}</h3><div class="gal">' +
        ''.join(f'<figure><a href="{it["src"]}" download="{os.path.basename(it["name"])}"><img loading="lazy" src="{it["src"]}" alt=""></a>'
                f'<figcaption>{html.escape(it["name"])}</figcaption></figure>' for it in grp['items']) + '</div>'
        for grp in gal if grp['items'])

    best_view = max(v_auc, key=lambda k: v_auc[k] or 0) if v_auc else None
    sections = f'''
<section id="s1"><h2><span class="n">1</span>Problem &amp; setup</h2>
<p class="lead">An intrusion detector for a microservice system can learn from <b>traffic captured on the system itself</b>,
or from a <b>public benchmark</b>. This work trains one graph-attention detector on each source and cross-tests them.</p>
{PIPELINE_SVG}
<div class="grid2"><div class="card"><h3>Cluster capture: class makeup per split</h3><div id="c_mk_cluster" class="chart"></div></div>
<div class="card"><h3>UNSW-NB15: class makeup per split</h3><div id="c_mk_unsw" class="chart"></div></div></div>
{notes("Motivation: public IDS benchmarks are not microservice systems. Is a benchmark-trained model useful for one?",
       f"Two data sources: our own Online Boutique + Istio capture ({n_cl_atk} attack types run by us) and UNSW-NB15 ({n_un_atk} attack families).",
       "Both L3/4 views come from Argus, so the 20 flow features are the same columns. That is what makes the cross-test possible.",
       "Splits: the cluster uses 3 separately captured sessions (train/val/test). UNSW uses a blocked temporal split 6/2/2, so every class appears in every split.")}
</section>

<section id="s2"><h2><span class="n">2</span>Method A: own capture, L3/4 + L7 two-view GAT</h2>
<p class="lead">Flows link to <b>hosts</b> (L3/4 view) and to the <b>observed service-call graph</b> (L7 view). A per-flow attention
weight β fuses the two views, so every alert can be attributed to one of them.</p>
<div class="card"><h3>View comparison on the cluster test session</h3>
<table><thead><tr><th>views</th><th>F1</th><th>precision</th><th>recall</th><th>FPR</th><th>ROC-AUC</th><th>PR-AUC</th><th>F1, all seeds</th><th>AUC, all seeds</th></tr></thead><tbody>{view_rows}</tbody></table>
<p class="foot">Source: {D["views_src"]}. {vw.get("both", {}).get("m", {}).get("n", 0):,} test flows (normal capped at 100k). Charts show seed 0.</p></div>
<div class="grid2"><div class="card"><h3>Metrics by view</h3><div id="c_view_bars" class="chart"></div></div>
<div class="card"><h3>Per-class detection by view</h3><div id="c_view_class" class="chart tall"></div></div></div>
<div class="grid2"><div class="card"><h3>Which view drives each alert? (β-L7 weight, fused model)</h3><div id="c_beta_box" class="chart tall"></div></div>
<div class="card"><h3>Per-flow view attention: alerts vs the rest</h3><div id="c_beta_hist" class="chart"></div></div></div>
{notes(f"Headline for A: the fused model reaches ROC-AUC {fmt(v_auc.get('both'))} (L3/4 only {fmt(v_auc.get('l34'))}, L7 only {fmt(v_auc.get('l7'))}). The best single number is <b>{best_view}</b>.",
       f"F1 by view: L3/4 {fmt(v_f1.get('l34'))} · L7 {fmt(v_f1.get('l7'))} · both {fmt(v_f1.get('both'))}.",
       f"Attention: {fmt(dom, 2) if dom is not None else '–'} of fused-model alerts lean on the L7 view (β-L7 &gt; 0.5). Point at the classes where the box sits right of 0.5.",
       "Caution when reading β: the attention leans on L3/4 even though L7-only beats L3/4-only. β says how the model mixes views, not how much each view is worth. The ablation rows are the evidence for L7's value.",
       f"Stability across seeds: L3/4 only {ms('l34', 'auc')} AUC, L7 only {ms('l7', 'auc')}, both {ms('both', 'auc')}. The L7 view makes training far more stable.",
       "Be honest about the cost: A's false-alarm rate at its saved threshold is the weak spot (see section 4).")}
</section>

<section id="s3"><h2><span class="n">3</span>Method B: UNSW-NB15, L3/4-only GAT</h2>
<p class="lead">UNSW-NB15 has no microservices, so only the host view is possible: flow → host → flow, 2 GATv2 rounds, the same
training recipe and the same 20 Argus features as A.</p>
<div class="grid2"><div class="card"><h3>Ablation over seeds (UNSW test)</h3>
<table><thead><tr><th>model</th><th>test F1 (mean ± sd)</th><th>test AUC (mean ± sd)</th><th>seeds</th></tr></thead><tbody>{seed_rows}</tbody></table>
<div id="c_seed_bars" class="chart short"></div></div>
<div class="card"><h3>Per-class detection, B on UNSW test</h3><div id="c_b_class" class="chart tall"></div></div></div>
{notes(f"B reaches F1 {fmt(s_l34.get('f1_mean'), 4)} and AUC {fmt(s_l34.get('auc_mean'), 4)} over {len(s_l34.get('seeds', []))} seeds. This is in line with the UNSW-NB15 literature.",
       f"But the ablations temper this: a flow-only MLP gets F1 {fmt(s_mlp.get('f1_mean'), 4)}, so the host graph adds nothing measurable on UNSW.",
       f"Dropping the TTL giveaway (sttl/dttl) costs only {fmt((s_l34.get('f1_mean') or 0) - (s_nt.get('f1_mean') or 0), 4)} F1. UNSW is close to saturated by per-flow features.",
       "Takeaway: high benchmark scores say more about the dataset than about the architecture.")}
</section>

<section id="s4"><h2><span class="n">4</span>A/B cross-test: does either model transfer?</h2>
<p class="lead">Every model scores the <b>same flows</b> from both test sets, each at its own validation-tuned threshold.
Both sets are capped at 100k normal and ≤20k per attack class.</p>
<div class="card"><table><thead><tr><th>model</th><th>test set</th><th></th><th>F1</th><th>precision</th><th>recall</th><th>FPR</th><th>ROC-AUC</th><th>PR-AUC</th></tr></thead><tbody>{ab_rows}</tbody></table></div>
<div class="grid2"><div class="card"><h3>ROC-AUC: training domain × test domain</h3><div id="c_heat" class="chart"></div></div>
<div class="card"><h3>Metrics by model <span class="seg" data-target="bars"></span></h3><div id="c_ab_bars" class="chart"></div></div></div>
<div class="grid2"><div class="card"><h3>ROC <span class="seg" data-target="roc"></span></h3><div id="c_roc" class="chart"></div></div>
<div class="card"><h3>Precision-recall <span class="seg" data-target="pr"></span></h3><div id="c_pr" class="chart"></div></div></div>
<div class="card"><h3>Per-class alert rate <span class="seg" data-target="cls"></span></h3><div id="c_ab_class" class="chart tall"></div></div>
<div class="card"><h3>Confusion matrices (row-normalised)</h3><div id="c_cm" class="chart cm"></div></div>
<div class="card"><h3>Score separation <span class="seg" data-target="hist"></span></h3><div id="c_ab_hist" class="chart"></div></div>
{notes(f"In-domain both work: A on cluster AUC {fmt(A_c_auc)}, B on UNSW AUC {fmt(B_u_auc)}.",
       f"Cross-domain both fail: A on UNSW AUC {fmt(g('A_unsw', 'roc_auc'))}, B on cluster AUC {fmt(g('B_cluster', 'roc_auc'))}, B' on cluster {fmt(g('B2_cluster', 'roc_auc'))}. F1 is 0 in every cross pair.",
       "AUC below 0.5 means the ranking is inverted: what one network calls suspicious looks normal in the other.",
       f"Point at the per-class chart on the cluster set: B misses every one of our attacks, including the floods. A has false alarms ({fmt(g('A_cluster', 'fpr'))} FPR) but catches {fmt(g('A_cluster', 'recall'))} of the attacks.")}
</section>

<section id="s5"><h2><span class="n">5</span>Why it does not transfer: domain shift</h2>
<div class="card"><h3>Feature distribution, cluster vs UNSW test flows <select id="featsel"></select></h3><div id="c_shift" class="chart"></div>
<p class="foot">Most common source TTLs. Cluster: {ttl_c}. UNSW: {ttl_u}.</p></div>
{notes("Same feature names, different worlds. Every in-cluster packet has TTL 64, while UNSW comes from routed hosts with TTL 31/254/62.",
       "Switch the selector to dur, sload and smeansz: rates and durations live in different ranges (a pod network vs a 2015 testbed).",
       "Removing TTL (B') does not fix it, because the shift is in almost every feature, not one giveaway.")}
</section>

<section id="s6"><h2><span class="n">6</span>Conclusions &amp; limitations</h2>
<div class="grid2"><div class="card"><h3>Conclusions</h3><ol>
<li>A detector trained on <b>the system's own traffic</b> works there: AUC {fmt(A_c_auc)}, recall {fmt(g('A_cluster', 'recall'))}.</li>
<li>A detector trained on <b>UNSW-NB15</b> is excellent on UNSW (AUC {fmt(B_u_auc)}) and useless on the cluster (AUC {fmt(g('B_cluster', 'roc_auc'))}). <b>Benchmark accuracy does not mean the model can be deployed.</b></li>
<li>On UNSW the graph adds nothing over a flow-only MLP, and TTL removal barely matters. The benchmark is saturated by per-flow features.</li>
<li>The L7 service-graph view exists only for a real microservice deployment, which is another reason to collect data in situ.</li></ol></div>
<div class="card"><h3>Limitations</h3><ul>
<li>One test session per domain; class caps (100k normal, ≤20k per attack class) mean rates are at the capped base rate.</li>
<li>A's false-alarm rate at its saved threshold is {fmt(g('A_cluster', 'fpr'))}. Threshold tuning or more normal-traffic variety is future work.</li>
<li>B has no L7 view, so the A/B compares data sources, with the architecture kept as close as possible.</li>
<li>The view comparison uses 3 seeds; the saved model.pt is a separate earlier run (best of 5 seeds), so its numbers differ slightly from the 'both' row.</li>
<li>No domain adaptation was tried: fine-tuning B on a little cluster data is the obvious next experiment.</li></ul></div></div>
<div class="card"><h3>Saved models</h3><table><thead><tr><th></th><th>checkpoint</th><th>threshold</th><th>val score</th><th>best seed</th><th># numeric features</th></tr></thead><tbody>{ck_rows}</tbody></table></div>
</section>

<section id="s7"><h2><span class="n">A</span>Appendix: all figures</h2>
<p class="lead">Every PNG the pipeline produced. Click an image to download it for slides.</p>{gallery}</section>'''

    return PAGE.replace('/*PLOTLY*/', get_plotlyjs()).replace('/*DATA*/', json.dumps(clean(D), separators=(',', ':'))) \
               .replace('<!--KPI-->', kpi_html).replace('<!--SECTIONS-->', sections) \
               .replace('<!--GEN-->', D['generated'])


PIPELINE_SVG = '''<svg class="pipe" viewBox="0 0 1100 230" role="img" aria-label="Pipeline: two data sources feed two models, both cross-tested">
<defs><marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0L10,5L0,10z" class="ah"/></marker></defs>
<g class="lane"><text x="10" y="22" class="lt">Own system</text>
<rect x="10" y="34" width="170" height="50" rx="8"/><text x="95" y="56">Online Boutique + Istio</text><text x="95" y="73" class="sm">11 attacks run by us</text>
<rect x="215" y="34" width="160" height="50" rx="8"/><text x="295" y="56">pcap + Envoy logs</text><text x="295" y="73" class="sm">3 sessions</text>
<rect x="410" y="34" width="160" height="50" rx="8"/><text x="490" y="56">Argus flows</text><text x="490" y="73" class="sm">+ service graph (L7)</text>
<rect x="605" y="34" width="190" height="50" rx="8" class="mA"/><text x="700" y="56">A: 2-view GAT</text><text x="700" y="73" class="sm">L3/4 + L7, model.pt</text></g>
<g class="lane"><text x="10" y="132" class="lt">Public benchmark</text>
<rect x="10" y="144" width="170" height="50" rx="8"/><text x="95" y="166">UNSW-NB15 raw</text><text x="95" y="183" class="sm">2.54M flows, 9 families</text>
<rect x="215" y="144" width="160" height="50" rx="8"/><text x="295" y="166">prepare_unsw.py</text><text x="295" y="183" class="sm">blocked split 6/2/2</text>
<rect x="410" y="144" width="160" height="50" rx="8"/><text x="490" y="166">Argus flows</text><text x="490" y="183" class="sm">same 20 features</text>
<rect x="605" y="144" width="190" height="50" rx="8" class="mB"/><text x="700" y="166">B: L3/4 GAT</text><text x="700" y="183" class="sm">host view only, model_unsw.pt</text></g>
<rect x="850" y="84" width="230" height="60" rx="8" class="x"/><text x="965" y="109">Cross-test</text><text x="965" y="127" class="sm">both models × both test sets</text>
<path d="M180,59H213M375,59H408M570,59H603M180,169H213M375,169H408M570,169H603M795,59C825,59 825,104 848,104M795,169C825,169 825,124 848,124" class="ed" marker-end="url(#ar)"/>
</svg>'''


PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Thesis results: own-capture GAT vs UNSW-NB15 GAT</title>
<style>
:root{color-scheme:light;--bg:#f7f7f5;--s1:#ffffff;--s2:#f0f0ee;--t1:#191919;--t2:#666666;--bd:#e3e3e0;--grid:#ececea;
--A:#257de0;--B:#f47230;--B2:#00b894;--norm:#999999;--atk:#e76f51;--acc:#257de0}
:root[data-theme=dark]{color-scheme:dark;--bg:#111111;--s1:#191919;--s2:#222222;--t1:#efefef;--t2:#9c9c9c;--bd:#2e2e2e;--grid:#2a2a2a;
--A:#338ced;--B:#e76624;--B2:#00a888;--norm:#8a8a8a;--atk:#eb6263;--acc:#338ced}
*{box-sizing:border-box}body{margin:0;font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--t1)}
header{padding:32px 32px 8px;max-width:1280px;margin:auto}h1{font-size:26px;margin:0 0 4px;text-wrap:balance}.sub{color:var(--t2);margin:0 0 18px}
nav{position:sticky;top:0;z-index:5;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(8px);border-bottom:1px solid var(--bd)}
nav .in{max-width:1280px;margin:auto;padding:8px 32px;display:flex;gap:4px;flex-wrap:wrap;align-items:center}
nav a{color:var(--t2);text-decoration:none;padding:5px 10px;border-radius:6px;font-size:14px}nav a:hover{background:var(--s2);color:var(--t1)}
nav .sp{flex:1}button.tg{background:var(--s1);color:var(--t1);border:1px solid var(--bd);border-radius:6px;padding:5px 10px;cursor:pointer;font:inherit;font-size:13px}
main{max-width:1280px;margin:auto;padding:0 32px 64px}section{padding-top:28px;scroll-margin-top:50px}
h2{font-size:21px;margin:12px 0 6px;display:flex;align-items:center;gap:10px}h2 .n{display:inline-grid;place-items:center;width:28px;height:28px;border-radius:50%;background:var(--acc);color:#fff;font-size:14px}
h3{font-size:15px;margin:0 0 10px;display:flex;align-items:center;gap:10px;flex-wrap:wrap}.lead{color:var(--t2);max-width:900px;margin:0 0 14px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.kpi{background:var(--s1);border:1px solid var(--bd);border-radius:10px;padding:14px 16px}.kl{color:var(--t2);font-size:13px}.kv{font-size:26px;font-weight:600;font-variant-numeric:tabular-nums}.ks{color:var(--t2);font-size:12.5px}
.card{background:var(--s1);border:1px solid var(--bd);border-radius:10px;padding:16px;margin:12px 0;min-width:0}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}.grid2 .card{margin:0}.grid2{margin:12px 0}@media(max-width:900px){.grid2{grid-template-columns:1fr}}
.chart{height:340px;width:100%}.chart.tall{height:520px}.chart.short{height:220px}.chart.cm{height:430px}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{padding:6px 8px;border-bottom:1px solid var(--bd);text-align:left}th{color:var(--t2);font-weight:500}
td.num{text-align:right;font-variant-numeric:tabular-nums}tr.x td{color:var(--t2)}.sw{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:7px}
.sA{background:var(--A)}.sB{background:var(--B)}.sB2{background:var(--B2)}.foot{color:var(--t2);font-size:12.5px;margin:8px 0 0}
.seg{display:inline-flex;border:1px solid var(--bd);border-radius:7px;overflow:hidden;font-weight:400}.seg button{background:transparent;border:0;color:var(--t2);padding:3px 10px;cursor:pointer;font:inherit;font-size:12.5px}
.seg button.on{background:var(--s2);color:var(--t1)}select{background:var(--s1);color:var(--t1);border:1px solid var(--bd);border-radius:6px;padding:3px 6px;font:inherit;font-size:13px}
details.notes{background:var(--s2);border-radius:8px;padding:8px 14px;margin:12px 0}details.notes summary{cursor:pointer;color:var(--t2);font-size:13.5px}details.notes li{margin:4px 0}
.pipe{width:100%;height:auto;background:var(--s1);border:1px solid var(--bd);border-radius:10px;padding:10px}
.pipe rect{fill:var(--s2);stroke:var(--bd)}.pipe rect.mA{stroke:var(--A);stroke-width:2}.pipe rect.mB{stroke:var(--B);stroke-width:2}.pipe rect.x{stroke:var(--t2);stroke-dasharray:4 3}
.pipe text{fill:var(--t1);font-size:13px;text-anchor:middle}.pipe text.sm{fill:var(--t2);font-size:11px}.pipe text.lt{text-anchor:start;fill:var(--t2);font-size:12px;font-weight:600}
.pipe .ed{fill:none;stroke:var(--t2);stroke-width:1.5}.pipe .ah{fill:var(--t2)}
.gal{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}figure{margin:0;background:var(--s1);border:1px solid var(--bd);border-radius:8px;padding:8px}
figure img{width:100%;background:#fff;border-radius:4px}figcaption{font-size:11.5px;color:var(--t2);word-break:break-all;margin-top:4px}
code{font-size:12.5px}@media print{nav,.seg,select,button{display:none}details.notes{display:none}section{break-inside:avoid}}
</style><script>/*PLOTLY*/</script></head><body>
<header><h1>Detecting attacks on a microservice system: own-capture GAT vs a UNSW-NB15 GAT</h1>
<p class="sub">Two-view (L3/4 + L7) graph attention on traffic captured from our Online Boutique cluster, vs an L3/4 graph attention
model trained on UNSW-NB15, cross-tested on both. Generated <!--GEN--> from the pipeline outputs.</p><div class="kpis"><!--KPI--></div></header>
<nav><div class="in"><a href="#s1">1 Setup</a><a href="#s2">2 Method A</a><a href="#s3">3 Method B</a><a href="#s4">4 A/B cross-test</a>
<a href="#s5">5 Domain shift</a><a href="#s6">6 Conclusions</a><a href="#s7">Appendix</a><span class="sp"></span><button class="tg" id="theme">Toggle dark</button></div></nav>
<main><!--SECTIONS--></main>
<script>
const D=/*DATA*/;
const MODELS=[['A','A: cluster 2-view GAT'],['B','B: UNSW L3/4 GAT'],['B2',"B': UNSW L3/4 GAT (no TTL)"]];
const SETS=[['cluster','Cluster test'],['unsw','UNSW test']];
const VIEWS=[['l34','L3/4 only'],['l7','L7 only'],['both','L3/4 + L7']];
const MET=[['f1','F1'],['precision','Precision'],['recall','Recall'],['roc_auc','ROC-AUC'],['pr_auc','PR-AUC'],['fpr','FPR (lower=better)']];
const state={bars:'cluster',roc:'cluster',pr:'cluster',cls:'cluster',hist:'cluster',feat:'sttl'};
const css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const VCOL=()=>({l34:css('--A'),l7:'#6a4ce2',both:css('--B2')});
function base(extra={}){const t=css('--t1'),t2=css('--t2'),g=css('--grid');
 return Object.assign({paper_bgcolor:'rgba(0,0,0,0)',plot_bgcolor:'rgba(0,0,0,0)',font:{family:'system-ui,sans-serif',size:12,color:t},
  margin:{l:56,r:16,t:10,b:44},legend:{orientation:'h',y:1.12,x:0,font:{size:11.5}},hoverlabel:{font:{size:12}},
  xaxis:{gridcolor:g,zerolinecolor:g,linecolor:t2,tickcolor:t2,automargin:true},yaxis:{gridcolor:g,zerolinecolor:g,linecolor:t2,tickcolor:t2,automargin:true},bargap:.25,bargroupgap:.08},extra)}
const CFG={displaylogo:false,responsive:true,displayModeBar:false};
const P=(id,data,lay)=>{const el=document.getElementById(id);if(el)Plotly.react(el,data,base(lay),CFG)};
const f3=x=>x==null?'–':x.toFixed(3);
const mcol=k=>css('--'+k);
function labsOf(obj){return Object.keys(obj).sort((a,b)=>(a!=='normal')-(b!=='normal')||a.localeCompare(b))}

function makeup(id,raw){const splits=['train','val','test'].filter(s=>raw[s]);if(!splits.length)return;
 const tot={};splits.forEach(s=>Object.entries(raw[s]).forEach(([k,v])=>tot[k]=(tot[k]||0)+v));
 const atk=Object.keys(tot).filter(k=>k!=='normal').sort((x,y)=>tot[y]-tot[x]);const keep=new Set(atk.slice(0,atk.length>7?6:7));
 const data={};splits.forEach(s=>{data[s]={};Object.entries(raw[s]).forEach(([k,v])=>{const kk=(k==='normal'||keep.has(k))?k:'other attacks';data[s][kk]=(data[s][kk]||0)+v})});
 const labs=['normal',...atk.filter(k=>keep.has(k)),...(atk.length>keep.size?['other attacks']:[])];
 const pal=['#257de0','#f47230','#00b894','#f2a600','#ee7fac','#008a17','#6a4ce2','#ec4647'];
 const tr=labs.map((l,i)=>({type:'bar',orientation:'h',name:l,y:splits,x:splits.map(s=>{const t=Object.values(data[s]).reduce((a,b)=>a+b,0);return (data[s][l]||0)/t}),
  customdata:splits.map(s=>data[s][l]||0),marker:{color:l==='normal'?css('--norm'):pal[(i-1+pal.length)%pal.length],line:{color:css('--s1'),width:1}},
  hovertemplate:'%{y} · '+l+': %{customdata:,} flows (%{x:.1%})<extra></extra>'}));
 P(id,tr,{barmode:'stack',xaxis:{tickformat:'.0%',title:'share of flows (normal in gray)',gridcolor:css('--grid')},legend:{orientation:'h',y:-0.25,font:{size:10.5}},margin:{l:50,r:10,t:6,b:110}})}

function viewBars(){const V=VIEWS.filter(v=>D.views[v[0]]);const c=VCOL();
 P('c_view_bars',V.map(([k,n])=>({type:'bar',name:n,x:MET.map(m=>m[1]),y:MET.map(m=>D.views[k].m[m[0]]),marker:{color:c[k]},
  hovertemplate:n+' · %{x}: %{y:.3f}<extra></extra>'})),{barmode:'group',yaxis:{range:[0,1.05],gridcolor:css('--grid')}})}
function classBars(id,entries,colorOf,labels){ // entries: [[name,key,per_class]]
 const labs=labsOf(Object.assign({},...entries.map(e=>e[2])));
 P(id,entries.map(([n,k,pc])=>({type:'bar',orientation:'h',name:n,y:labs.map(l=>`${l} (n=${(pc[l]||{}).n||0})`),x:labs.map(l=>(pc[l]||{}).rate||0),
  marker:{color:colorOf(k)},hovertemplate:n+'<br>%{y}: %{x:.3f}<extra></extra>',
  texttemplate:labels?'%{x:.2f}':'',textposition:'outside',textfont:{size:9.5,color:css('--t2')},cliponaxis:false})),
  {barmode:'group',xaxis:{range:[0,1.1],title:'alert rate (detection for attacks / false alarm for normal)',gridcolor:css('--grid')},yaxis:{autorange:'reversed'},margin:{l:150,r:16,t:10,b:48}})}
function betaBox(){const b=(D.views.both||{}).beta_box;if(!b)return;const labs=Object.keys(b).sort((x,y)=>b[x].q[2]-b[y].q[2]);
 P('c_beta_box',[{type:'box',orientation:'h',y:labs.map(l=>`${l} (n=${b[l].n})`),lowerfence:labs.map(l=>b[l].q[0]),q1:labs.map(l=>b[l].q[1]),median:labs.map(l=>b[l].q[2]),
  q3:labs.map(l=>b[l].q[3]),upperfence:labs.map(l=>b[l].q[4]),marker:{color:'#6a4ce2'},line:{color:'#6a4ce2',width:1.5},fillcolor:'rgba(106,76,226,.25)',name:'β_L7 of alerts',
  hoverinfo:'x+y'}],{xaxis:{range:[0,1],title:'L7 view weight (0 = all L3/4, 1 = all L7); whiskers = 5–95%',gridcolor:css('--grid')},showlegend:false,margin:{l:150,r:16,t:10,b:48},
  shapes:[{type:'line',x0:.5,x1:.5,yref:'paper',y0:0,y1:1,line:{dash:'dash',color:css('--t2'),width:1}}]})}
function betaHist(){const h=(D.views.both||{}).beta_hist;if(!h)return;const mid=h.edges.slice(0,-1).map((e,i)=>(e+h.edges[i+1])/2);
 P('c_beta_hist',[{type:'bar',name:'not alerted',x:mid,y:h.other,marker:{color:css('--norm')},hovertemplate:'β_L7 %{x:.3f}: %{y:,}<extra>not alerted</extra>'},
  {type:'bar',name:'alerts',x:mid,y:h.alert,marker:{color:'#6a4ce2'},hovertemplate:'β_L7 %{x:.3f}: %{y:,}<extra>alerts</extra>'}],
  {barmode:'overlay',bargap:0,xaxis:{title:'L7 view weight',range:[0,1],gridcolor:css('--grid')},yaxis:{title:'flows',type:'log',gridcolor:css('--grid')}})}
function seedBars(){const rows=[['GAT (B)','l34',css('--B')],['MLP baseline','mlp',css('--norm')],["GAT no TTL (B')",'l34_nottl',css('--B2')]].filter(r=>D.seeds[r[1]]);
 P('c_seed_bars',['f1','auc'].map((m,j)=>({type:'bar',name:m==='f1'?'test F1':'test AUC',x:rows.map(r=>r[0]),y:rows.map(r=>D.seeds[r[1]][m+'_mean']),
  error_y:{type:'data',array:rows.map(r=>D.seeds[r[1]][m+'_std']),color:css('--t2'),thickness:1.2},marker:{color:j?css('--t2'):css('--A')},
  hovertemplate:'%{x}: %{y:.4f}<extra>'+(m==='f1'?'F1':'AUC')+'</extra>'})),{barmode:'group',yaxis:{range:[0.95,1.0],gridcolor:css('--grid')},margin:{l:56,r:10,t:30,b:30}})}
const has=(m,s)=>D.ab[m+'_'+s];
function abBars(){const s=state.bars;const M=MODELS.filter(([k])=>has(k,s));
 P('c_ab_bars',M.map(([k,n])=>({type:'bar',name:n,x:MET.map(m=>m[1]),y:MET.map(m=>D.ab[k+'_'+s].m[m[0]]),marker:{color:mcol(k)},hovertemplate:n+' · %{x}: %{y:.3f}<extra></extra>'})),
  {barmode:'group',yaxis:{range:[0,1.05],gridcolor:css('--grid')}})}
function heat(){const M=MODELS.filter(([k])=>has(k,'cluster')||has(k,'unsw'));const z=M.map(([k])=>SETS.map(([s])=>has(k,s)?D.ab[k+'_'+s].m.roc_auc:null));
 P('c_heat',[{type:'heatmap',z,x:SETS.map(s=>'test: '+s[1]),y:M.map(m=>m[1]),zmin:0,zmax:1,colorscale:[[0,css('--s2')],[1,css('--A')]],showscale:true,
  text:z.map(r=>r.map(f3)),texttemplate:'%{text}',textfont:{size:15},hovertemplate:'%{y}<br>%{x}: AUC %{z:.3f}<extra></extra>',colorbar:{thickness:10,title:{text:'AUC',side:'right'}}}],
  {yaxis:{autorange:'reversed'},margin:{l:200,r:10,t:10,b:40}})}
function curves(kind){const s=state[kind];const M=MODELS.filter(([k])=>has(k,s));
 const tr=M.flatMap(([k,n])=>{const r=D.ab[k+'_'+s];const c=r[kind];const auc=kind==='roc'?r.m.roc_auc:r.m.pr_auc;
  const op=kind==='roc'?[r.op.fpr,r.op.tpr]:[r.op.tpr,r.op.prec];
  return [{type:'scatter',mode:'lines',name:`${n} (${kind==='roc'?'AUC':'AP'} ${f3(auc)})`,x:c.x,y:c.y,line:{color:mcol(k),width:2},legendgroup:k,
   hovertemplate:(kind==='roc'?'FPR %{x:.3f}<br>TPR %{y:.3f}':'recall %{x:.3f}<br>precision %{y:.3f}')+'<extra>'+n+'</extra>'},
   {type:'scatter',mode:'markers',x:[op[0]],y:[op[1]],marker:{size:11,color:mcol(k),line:{color:css('--s1'),width:2}},legendgroup:k,showlegend:false,
   hovertemplate:'operating point<br>%{x:.3f}, %{y:.3f}<extra>'+n+'</extra>'}]});
 if(kind==='roc')tr.push({type:'scatter',mode:'lines',x:[0,1],y:[0,1],line:{dash:'dash',color:css('--t2'),width:1},showlegend:false,hoverinfo:'skip'});
 P('c_'+kind,tr,{xaxis:{range:[0,1],title:kind==='roc'?'false positive rate':'recall',gridcolor:css('--grid')},yaxis:{range:[0,1.02],title:kind==='roc'?'true positive rate':'precision',gridcolor:css('--grid')},legend:{orientation:'h',y:1.2,x:0,font:{size:11}},margin:{l:56,r:16,t:40,b:44}})}
function abClass(){const s=state.cls;classBars('c_ab_class',MODELS.filter(([k])=>has(k,s)).map(([k,n])=>[n,k,D.ab[k+'_'+s].per_class]),mcol,true)}
function cms(){const M=MODELS.filter(([k])=>has(k,'cluster')&&has(k,'unsw'));const tr=[];const ann=[];const rows=M.length;
 M.forEach(([k,n],i)=>SETS.forEach(([s,sn],j)=>{const cm=D.ab[k+'_'+s].cm;const z=cm.map(r=>{const t=r[0]+r[1]||1;return r.map(v=>v/t)});const ax=i*2+j+1;
  tr.push({type:'heatmap',z,x:['pred Normal','pred Attack'],y:['true Normal','true Attack'],zmin:0,zmax:1,colorscale:[[0,css('--s2')],[1,mcol(k)]],showscale:false,
   xaxis:'x'+ax,yaxis:'y'+ax,text:z.map((r,a)=>r.map((v,b)=>`${v.toFixed(2)}<br>(${cm[a][b].toLocaleString()})`)),texttemplate:'%{text}',hovertemplate:n+' on '+sn+'<br>%{y} → %{x}: %{z:.3f}<extra></extra>'});
  ann.push({text:`<b>${n}</b> on ${sn}`,xref:'x'+ax+' domain',yref:'y'+ax+' domain',x:.5,y:1.18,showarrow:false,font:{size:11}})}));
 const lay={grid:{rows,columns:2,pattern:'independent',ygap:.45,xgap:.25},annotations:ann,margin:{l:90,r:10,t:30,b:30}};
 for(let a=1;a<=rows*2;a++){lay['yaxis'+(a>1?a:'')]={autorange:'reversed',tickfont:{size:10}};lay['xaxis'+(a>1?a:'')]={tickfont:{size:10}}}
 P('c_cm',tr,lay)}
function abHist(){const s=state.hist;const M=MODELS.filter(([k])=>has(k,s));const tr=[];const lay={grid:{rows:1,columns:M.length,pattern:'independent',xgap:.08},annotations:[],barmode:'overlay',bargap:0,showlegend:true};
 M.forEach(([k,n],i)=>{const h=D.ab[k+'_'+s].hist;const mid=h.edges.slice(0,-1).map((e,j)=>(e+h.edges[j+1])/2);const ax=i?String(i+1):'';
  tr.push({type:'bar',x:mid,y:h.normal,name:'true normal',legendgroup:'n',showlegend:!i,marker:{color:css('--norm')},opacity:.7,xaxis:'x'+ax,yaxis:'y'+ax,hovertemplate:'p %{x:.3f}: %{y:,}<extra>normal</extra>'},
   {type:'bar',x:mid,y:h.attack,name:'true attack',legendgroup:'a',showlegend:!i,marker:{color:css('--atk')},opacity:.7,xaxis:'x'+ax,yaxis:'y'+ax,hovertemplate:'p %{x:.3f}: %{y:,}<extra>attack</extra>'});
  lay['xaxis'+ax]={range:[0,1],title:{text:'p_attack · '+n,font:{size:11}},gridcolor:css('--grid')};lay['yaxis'+ax]={type:'log',gridcolor:css('--grid'),title:i?'':'flows (log)'};
  const th=(D.ckpt[k]||{}).threshold;if(th!=null)(lay.shapes=lay.shapes||[]).push({type:'line',xref:'x'+ax,yref:'y'+ax+' domain',x0:th,x1:th,y0:0,y1:1,line:{dash:'dash',color:css('--t1'),width:1}})});
 P('c_ab_hist',tr,lay)}
function shift(){const f=state.feat;const h=D.shift[f];if(!h)return;const mid=h.edges.slice(0,-1).map((e,i)=>(e+h.edges[i+1])/2);
 P('c_shift',[['cluster','Cluster test',css('--A')],['unsw','UNSW test',css('--B')]].map(([k,n,c])=>({type:'bar',name:n,x:mid,y:h[k],marker:{color:c},opacity:.6,
  hovertemplate:'log1p('+f+') ≈ %{x:.2f}: %{y:.1%}<extra>'+n+'</extra>'})),{barmode:'overlay',bargap:0,xaxis:{title:'log1p('+f+')',gridcolor:css('--grid')},yaxis:{title:'share of flows',tickformat:'.0%',gridcolor:css('--grid')}})}

function segs(){document.querySelectorAll('.seg').forEach(el=>{const t=el.dataset.target;el.innerHTML='';SETS.forEach(([s,n])=>{const b=document.createElement('button');b.textContent=n;
 b.className=state[t]===s?'on':'';b.onclick=()=>{state[t]=s;segs();draw[t]()};el.appendChild(b)})})}
const draw={bars:abBars,roc:()=>curves('roc'),pr:()=>curves('pr'),cls:abClass,hist:abHist};
function all(){makeup('c_mk_cluster',D.data.cluster);makeup('c_mk_unsw',D.data.unsw);viewBars();const c=VCOL();
 classBars('c_view_class',VIEWS.filter(v=>D.views[v[0]]).map(([k,n])=>[n,k,D.views[k].per_class]),k=>c[k]);betaBox();betaHist();seedBars();
 classBars('c_b_class',[['B: UNSW L3/4 GAT','B',(D.ab.B_unsw||{}).per_class||{}],["B': no TTL",'B2',(D.ab.B2_unsw||{}).per_class||{}]],mcol);
 heat();Object.values(draw).forEach(f=>f());cms();shift()}
const sel=document.getElementById('featsel');Object.keys(D.shift).forEach(f=>{const o=document.createElement('option');o.value=o.textContent=f;sel.appendChild(o)});
sel.value=state.feat;sel.onchange=()=>{state.feat=sel.value;shift()};
const root=document.documentElement;const saved=localStorage.getItem('thesis-theme');
root.dataset.theme=saved||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light');
document.getElementById('theme').onclick=()=>{root.dataset.theme=root.dataset.theme==='dark'?'light':'dark';localStorage.setItem('thesis-theme',root.dataset.theme);all()};
segs();all();
</script></body></html>'''


def main():
    D, gal = collect()
    out = os.path.join(HERE, 'index_ab.html')
    with open(out, 'w') as f:
        f.write(build_html(D, gal))
    print(f'wrote {out} ({os.path.getsize(out) / 1e6:.1f} MB)')


if __name__ == '__main__':
    main()

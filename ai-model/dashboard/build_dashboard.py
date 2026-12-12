"""
Build the offline thesis dashboard for the CURRENT approach only: an L3/4 graph attention network
(flow <-> host, GATv2) trained on UNSW-NB15.  ->  ai-model/dashboard/index.html

Reads ONLY existing outputs (never retrains):
  ab_results/explain/{B,B2}_unsw/explanations.csv   per-flow scores on the UNSW test set (B, B' = no TTL)
  ab_results/logs/train_unsw_*.log                  per-seed results (GAT, MLP baseline, GAT without TTL)
  unsw/data/*/netflows.csv                          class makeup per split
  model_unsw*.pt                                    thresholds / val scores
  unsw/explain/*/*.png, ab_results/explain/{B,B2}_unsw/*.png   appendix gallery

(The older A/B cross-test dashboard is kept in build_dashboard_ab.py -> index_ab.html.)
Charts are Plotly with plotly.js INLINED, so the file works with no network (defense room).

  .venv/bin/python dashboard/build_dashboard.py            # -> dashboard/index.html
"""
import base64, glob, html, json, os, re, sys, datetime
import numpy as np
import pandas as pd
from sklearn.metrics import (average_precision_score, confusion_matrix, precision_recall_curve,
                             roc_auc_score, roc_curve)

HERE = os.path.dirname(os.path.abspath(__file__))
AI = os.path.dirname(HERE)
sys.path.insert(0, AI); sys.path.insert(0, os.path.join(AI, 'unsw'))
import unsw_l34_gat as ub            # noqa: E402
from plotly.offline import get_plotlyjs   # noqa: E402

AB = os.path.join(AI, 'ab_results')
MODELS = [('B', 'L3/4 GAT'), ('B2', 'L3/4 GAT without TTL')]
CKPT = [('B', 'model_unsw.pt'), ('B2', 'model_unsw_nottl.pt')]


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
    """df with label, p_attack, is_alert -> metrics + curves + hist + per-class + confusion + score quantiles."""
    y = (df['label'].astype(str).str.lower() != 'normal').astype(int).values
    p = df['p_attack'].astype(float).values
    al = df['is_alert'].astype(str).str.lower().isin(['true', '1']).values.astype(int)
    tn, fp, fn, tp = confusion_matrix(y, al, labels=[0, 1]).ravel()
    prec, rec = tp / max(tp + fp, 1), tp / max(tp + fn, 1)
    m = dict(f1=2 * prec * rec / max(prec + rec, 1e-12), precision=prec, recall=rec, fpr=fp / max(fp + tn, 1),
             roc_auc=roc_auc_score(y, p), pr_auc=average_precision_score(y, p),
             n=len(y), n_attack=int(y.sum()), attack_rate=y.mean())
    fx, fy, _ = roc_curve(y, p); fx, fy = thin(fx, fy)
    pr_p, pr_r, _ = precision_recall_curve(y, p); pr_r, pr_p = thin(pr_r, pr_p)
    bins = np.linspace(0, 1, 41)
    lab = df['label'].astype(str)
    per = df.assign(_a=al).groupby(lab)['_a'].agg(['mean', 'size'])
    box = {k: dict(q=np.quantile(g, [.05, .25, .5, .75, .95]), n=len(g)) for k, g in df.groupby(lab)['p_attack']}
    return dict(m=m, roc=dict(x=fx, y=fy), pr=dict(x=pr_r, y=pr_p),
                op=dict(fpr=m['fpr'], tpr=m['recall'], prec=m['precision']),
                hist=dict(edges=bins, normal=np.histogram(p[y == 0], bins)[0], attack=np.histogram(p[y == 1], bins)[0]),
                per_class={k: dict(rate=r['mean'], n=int(r['size'])) for k, r in per.iterrows()},
                box=box, cm=[[int(tn), int(fp)], [int(fn), int(tp)]])


def label_counts(path):
    return pd.read_csv(path, usecols=['label'])['label'].fillna('normal').astype(str).str.strip().value_counts().to_dict()


def parse_seed_log(path):
    if not os.path.exists(path):
        return None
    seeds = [dict(seed=int(s), f1=float(f), auc=float(a)) for s, f, a in
             re.findall(r'seed (\d+): test F1 ([\d.]+) \| AUC ([\d.]+)', open(path).read())]
    if not seeds:
        return None
    f1, auc = np.array([s['f1'] for s in seeds]), np.array([s['auc'] for s in seeds])
    return dict(seeds=seeds, f1_mean=f1.mean(), f1_std=f1.std(), auc_mean=auc.mean(), auc_std=auc.std())


def img64(path):
    return 'data:image/png;base64,' + base64.b64encode(open(path, 'rb').read()).decode()


FVIEWS = [('l34', 'L3/4 only (cluster)'), ('l7', 'L7 only (CSIC → cluster)'), ('fused', 'Cross-view fused')]
FCOLS = {'l34': ('p_l34_max', 'alert_l34'), 'l7': ('p_l7_max', 'alert_l7'),
         'fused': ('p_fused_stack', 'alert_fused_stack')}


def fusion_data():
    """Standalone L3/4 vs standalone L7 (CSIC) vs the late-fusion cross-view, from l7/fuse.py's
    ab_results/fusion_buckets.csv + fusion_by_class.csv. Returns None if those don't exist yet."""
    bpath = os.path.join(AB, 'fusion_buckets.csv')
    if not os.path.exists(bpath):
        return None
    df = pd.read_csv(bpath)
    y = df['y'].astype(int).values
    res = {}
    for k, (pc, ac) in FCOLS.items():
        p = df[pc].astype(float).values
        al = df[ac].astype(int).values
        tn, fp, fn, tp = confusion_matrix(y, al, labels=[0, 1]).ravel()
        prec, rec = tp / max(tp + fp, 1), tp / max(tp + fn, 1)
        one = len(set(y.tolist())) < 2
        fx, fy, _ = roc_curve(y, p); fx, fy = thin(fx, fy)
        res[k] = dict(m=dict(f1=2 * prec * rec / max(prec + rec, 1e-12), precision=prec, recall=rec,
                             fpr=fp / max(fp + tn, 1), roc_auc=None if one else roc_auc_score(y, p),
                             pr_auc=None if one else average_precision_score(y, p)),
                      roc=dict(x=fx, y=fy), op=dict(fpr=al[y == 0].mean(), tpr=al[y == 1].mean()),
                      cm=[[int(tn), int(fp)], [int(fn), int(tp)]])
    bc = os.path.join(AB, 'fusion_by_class.csv')
    per = pd.read_csv(bc).to_dict('records') if os.path.exists(bc) else []
    best = max(res['l34']['m']['f1'], res['l7']['m']['f1'])
    return dict(views=[{'key': k, 'name': n} for k, n in FVIEWS], res=res, per_class=per,
                n_buckets=int(len(df)), n_attack=int(y.sum()), f1_lift=res['fused']['m']['f1'] - best)


# ----------------------------------------------------------------------------- collect
def collect():
    D = {'generated': datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}
    print('checkpoints'); ck = {}
    for short, f in CKPT:
        p = os.path.join(AI, f)
        if os.path.exists(p):
            c = ub.load_checkpoint(p)
            ck[short] = dict(file=f, threshold=c['threshold'], val=c['val_score'], seed=c['best_seed'],
                             n_feat=len(c['feat']['num']))
    D['ckpt'] = ck

    print('dataset makeup')
    D['data'] = {}
    for split in ('train', 'val', 'test'):
        u = os.path.join(AI, 'unsw', 'data', split, 'netflows.csv')
        if os.path.exists(u):
            D['data'][split] = label_counts(u)

    print('seed logs')
    D['seeds'] = {k: parse_seed_log(os.path.join(AB, 'logs', f'train_unsw_{k}.log')) for k in ('l34', 'mlp', 'l34_nottl')}

    print('test-set scores')
    D['res'] = {}
    for short, _ in MODELS:
        p = os.path.join(AB, 'explain', f'{short}_unsw', 'explanations.csv')
        if os.path.exists(p):
            D['res'][short] = evaluate(pd.read_csv(p, low_memory=False))

    print('images')
    groups = [('L3/4 GAT, training run (UNSW test)', sorted(glob.glob(os.path.join(AI, 'unsw', 'explain', '*', '*.png')))),
              ('L3/4 GAT, saved checkpoint on UNSW test', sorted(glob.glob(os.path.join(AB, 'explain', 'B_unsw', '*.png')))),
              ('L3/4 GAT without TTL, saved checkpoint on UNSW test', sorted(glob.glob(os.path.join(AB, 'explain', 'B2_unsw', '*.png'))))]
    gal = [dict(group=g, items=[dict(name=os.path.relpath(f, AI), src=img64(f)) for f in files]) for g, files in groups]

    print('cross-view fusion')
    D['fusion'] = fusion_data()
    return D, gal


# ----------------------------------------------------------------------------- page
def fmt(x, d=3):
    return '–' if x is None else f'{x:.{d}f}'


def build_html(D, gal):
    R, sd, ck = D['res'], D['seeds'], D['ckpt']
    mB = (R.get('B') or {}).get('m', {})
    mB2 = (R.get('B2') or {}).get('m', {})
    s_l34, s_mlp, s_nt = sd.get('l34') or {}, sd.get('mlp') or {}, sd.get('l34_nottl') or {}
    test = D['data'].get('test', {})
    n_fam = len([k for k in test if k != 'normal'])
    n_raw = sum(sum(v.values()) for v in D['data'].values())
    pc = (R.get('B') or {}).get('per_class', {})
    atk_pc = {k: v for k, v in pc.items() if k != 'normal'}
    worst = sorted(atk_pc.items(), key=lambda kv: kv[1]['rate'])[:3]
    best = sorted(atk_pc.items(), key=lambda kv: -kv[1]['rate'])[:3]
    min_rate = min((v['rate'] for v in atk_pc.values()), default=0)
    lst = lambda xs: ', '.join(f'{k} ({v["rate"]:.2f})' for k, v in xs)

    def notes(*items):
        return ('<details class="notes"><summary>Presenter notes</summary><ul>' +
                ''.join(f'<li>{i}</li>' for i in items) + '</ul></details>')

    kpis = [('ROC-AUC (test)', fmt(mB.get('roc_auc'), 4), f'PR-AUC {fmt(mB.get("pr_auc"), 4)}'),
            ('F1 (test)', fmt(mB.get('f1'), 4), f'{len(s_l34.get("seeds", []))}-seed mean {fmt(s_l34.get("f1_mean"), 4)} ± {fmt(s_l34.get("f1_std"), 4)}'),
            ('Recall · false-alarm rate', f'{fmt(mB.get("recall"))} · {fmt(mB.get("fpr"), 4)}', f'at threshold {fmt((ck.get("B") or {}).get("threshold"))}'),
            ('Test flows scored', f'{mB.get("n", 0):,}', f'{mB.get("n_attack", 0):,} attacks across {n_fam} families')]
    kpi_html = ''.join(f'<div class="kpi"><div class="kl">{a}</div><div class="kv">{b}</div><div class="ks">{c}</div></div>'
                       for a, b, c in kpis)

    res_rows = ''.join(
        f'<tr><td><span class="sw s{k}"></span>{html.escape(n)}</td>' +
        ''.join(f'<td class="num">{fmt(R[k]["m"][x], 4)}</td>' for x in ('f1', 'precision', 'recall', 'fpr', 'roc_auc', 'pr_auc')) +
        f'<td class="num">{fmt((ck.get(k) or {}).get("threshold"))}</td></tr>'
        for k, n in MODELS if k in R)
    seed_rows = ''.join(
        f'<tr><td>{n}</td><td class="num">{fmt(s.get("f1_mean"), 4)} ± {fmt(s.get("f1_std"), 4)}</td>'
        f'<td class="num">{fmt(s.get("auc_mean"), 4)} ± {fmt(s.get("auc_std"), 4)}</td><td class="num">{len(s.get("seeds", []))}</td></tr>'
        for n, s in (('L3/4 GAT (flow ↔ host graph)', s_l34), ('MLP, flow features only (no graph)', s_mlp),
                     ('L3/4 GAT without sttl/dttl', s_nt)) if s)
    ck_rows = ''.join(f'<tr><td>{dict(MODELS)[k]}</td><td><code>{c["file"]}</code></td><td class="num">{fmt(c["threshold"])}</td>'
                      f'<td class="num">{fmt(c["val"], 4)}</td><td class="num">{c["seed"]}</td><td class="num">{c["n_feat"]}</td></tr>'
                      for k, c in ck.items())
    split_rows = ''.join(
        f'<tr><td>{s}</td><td class="num">{sum(D["data"][s].values()):,}</td><td class="num">{D["data"][s].get("normal", 0):,}</td>'
        f'<td class="num">{sum(v for k, v in D["data"][s].items() if k != "normal"):,}</td></tr>'
        for s in ('train', 'val', 'test') if s in D['data'])

    gallery = ''.join(
        f'<h3>{html.escape(grp["group"])}</h3><div class="gal">' +
        ''.join(f'<figure><a href="{it["src"]}" download="{os.path.basename(it["name"])}"><img loading="lazy" src="{it["src"]}" alt=""></a>'
                f'<figcaption>{html.escape(it["name"])}</figcaption></figure>' for it in grp['items']) + '</div>'
        for grp in gal if grp['items'])

    d_ttl = (s_l34.get('f1_mean') or 0) - (s_nt.get('f1_mean') or 0)
    d_mlp = (s_l34.get('f1_mean') or 0) - (s_mlp.get('f1_mean') or 0)

    F = D.get('fusion')
    if F:
        VC = {'l34': 'B', 'l7': 'B2', 'fused': 'C'}
        fmets = [('f1', 'F1'), ('precision', 'precision'), ('recall', 'recall'), ('fpr', 'FPR'),
                 ('roc_auc', 'ROC-AUC'), ('pr_auc', 'PR-AUC')]
        fmrows = ''.join(f'<tr><td><span class="sw s{VC[v["key"]]}"></span>{html.escape(v["name"])}</td>' +
                         ''.join(f'<td class="num">{fmt(F["res"][v["key"]]["m"][x], 4)}</td>' for x, _ in fmets) + '</tr>'
                         for v in F['views'])
        fcrows = ''.join(f'<tr><td>{html.escape(v["name"])}</td>' +
                         ''.join(f'<td class="num">{F["res"][v["key"]]["cm"][a][b]:,}</td>'
                                 for a, b in ((0, 0), (0, 1), (1, 0), (1, 1))) + '</tr>'
                         for v in F['views'])
        fusion_html = f'''
<section id="s6"><h2><span class="n">6</span>Cross-view fusion (cluster): standalone views vs late fusion</h2>
<p class="lead">A separate experiment from the UNSW model above, on the Online-Boutique cluster capture: a standalone
<b>L3/4</b> host GAT and a standalone <b>L7</b> payload GAT (trained on CSIC-2010, applied cross-domain) are scored
independently, then <b>late-fused</b> with a logistic stack at the (client-IP, 60&nbsp;s window) level. Fusion keeps the
L3/4 recall while the L7 view trims false alarms: F1 lifts {F['f1_lift']:+.3f} over the better single view.</p>
<div class="grid2"><div class="card"><h3>Detection metrics (bucket level)</h3><div id="c_fbars" class="chart"></div></div>
<div class="card"><h3>ROC (bucket level)</h3><div id="c_froc" class="chart"></div></div></div>
<div class="card"><table><thead><tr><th>view</th>{''.join(f'<th>{l}</th>' for _, l in fmets)}</tr></thead><tbody>{fmrows}</tbody></table>
<p class="foot">{F['n_buckets']:,} (client, window) buckets, {F['n_attack']} attack. Confusion counts:</p>
<table><thead><tr><th>view</th><th>TN</th><th>FP</th><th>FN</th><th>TP</th></tr></thead><tbody>{fcrows}</tbody></table></div>
<div class="card"><h3>Per attack family — fused detection with L3/4 and L7 coverage</h3><div id="c_fcls" class="chart tall"></div></div>
{notes("The two views are genuinely independent: L3/4 from Argus packet flows, L7 from HTTP request content (CSIC-trained).",
       "Complementary coverage: injection/fuzzing carry L7 coverage; volumetric floods rely on the L3/4 view.",
       "Fusion is at the (client, time-window) level, not an exact per-flow join - requests.csv and netflows.csv are independent captures.")}
</section>'''
    else:
        fusion_html = ''
    sections = f'''
<section id="s1"><h2><span class="n">1</span>Data: UNSW-NB15</h2>
<p class="lead">UNSW-NB15 is a public network-intrusion benchmark: {n_raw:,} Argus flows with source and destination IPs and
{n_fam} attack families. It has packet-level (L3/4) information only, no application or service-call data, so the detector
is built on the <b>flow ↔ host</b> graph.</p>
{PIPELINE_SVG}
<div class="grid2"><div class="card"><h3>Class makeup per split</h3><div id="c_mk" class="chart"></div></div>
<div class="card"><h3>Split sizes</h3><table><thead><tr><th>split</th><th>flows</th><th>normal</th><th>attack</th></tr></thead><tbody>{split_rows}</tbody></table>
<p class="foot">Blocked temporal split: flows are sorted by start time, cut into 20,000-flow blocks, and the blocks are dealt out 6/2/2.
Each block stays time-local, so the per-split host graph is realistic, and every attack family appears in every split.
For training and scoring each split is capped at 100k normal and ≤20k flows per attack family (fits the 4 GB GPU).</p></div></div>
{notes(f"UNSW-NB15: {n_raw:,} flows, {n_fam} attack families, captured with Argus. We use the 20 numeric Argus flow features plus proto and state.",
       "Why a blocked temporal split: a random split leaks near-duplicate flows between train and test; a single time cut would leave whole attack families out of test.",
       "The data has L3/4 information only, so the graph links flows to the hosts that send and receive them.")}
</section>

<section id="s2"><h2><span class="n">2</span>Model: L3/4 graph attention network</h2>
<p class="lead">Each flow is a node with its 20 Argus features + protocol/state. Each flow links to its source and destination host.
Two GATv2 rounds pass messages flow → host → flow, so a flow's score also reflects what else its hosts are doing.
A 2-layer MLP head with softmax gives <code>p_attack</code>, and the alert threshold is tuned on the validation split.</p>
<div class="card"><table><thead><tr><th>setting</th><th>value</th></tr></thead><tbody>
<tr><td>graph</td><td>bipartite flow ↔ host (L3/4), full-batch per split</td></tr>
<tr><td>layers</td><td>2 × GATv2 (flow→host, host→flow), 4 heads × 32 = 128 dims, dropout 0.3, residual; hosts start from a learned token</td></tr>
<tr><td>features</td><td>20 Argus numeric (log + standardised) + one-hot proto/state</td></tr>
<tr><td>training</td><td>AdamW (lr 5e-3), 10-epoch warmup + cosine decay, gradient clipping 1.0, √(inverse-frequency) weighted cross-entropy, 250 epochs</td></tr>
<tr><td>model selection</td><td>epoch with the best validation ROC-AUC; threshold = best validation F1; best of 5 seeds saved</td></tr>
</tbody></table></div>
<div class="card"><h3>Saved checkpoints</h3><table><thead><tr><th>model</th><th>file</th><th>threshold</th><th>val score</th><th>best seed</th><th># numeric features</th></tr></thead><tbody>{ck_rows}</tbody></table></div>
{notes("The graph lets a flow borrow evidence from its hosts: a scanner touches many hosts, a flood target receives many similar flows.",
       "Everything that decides the model (epoch, threshold, seed) is chosen on validation. The test split is touched once.")}
</section>

<section id="s3"><h2><span class="n">3</span>Results on the UNSW-NB15 test split</h2>
<div class="card"><table><thead><tr><th>model</th><th>F1</th><th>precision</th><th>recall</th><th>FPR</th><th>ROC-AUC</th><th>PR-AUC</th><th>threshold</th></tr></thead><tbody>{res_rows}</tbody></table>
<p class="foot">{mB.get("n", 0):,} test flows ({mB.get("attack_rate", 0):.1%} attack after capping), each model at its own validation-tuned threshold.</p></div>
<div class="grid2"><div class="card"><h3>ROC (x-axis zoomed to FPR ≤ 0.1)</h3><div id="c_roc" class="chart"></div></div>
<div class="card"><h3>Precision-recall (y-axis zoomed to ≥ 0.8)</h3><div id="c_pr" class="chart"></div></div></div>
<div class="grid2"><div class="card"><h3>Confusion matrix (row-normalised) <span class="seg" data-target="cm"></span></h3><div id="c_cm" class="chart"></div></div>
<div class="card"><h3>Score separation <span class="seg" data-target="hist"></span></h3><div id="c_hist" class="chart"></div></div></div>
{notes(f"ROC-AUC {fmt(mB.get('roc_auc'), 4)} and F1 {fmt(mB.get('f1'), 4)} on held-out flows, with recall {fmt(mB.get('recall'))} at a false-alarm rate of {fmt(mB.get('fpr'), 4)}.",
       "The dots on the curves are the operating points at the saved thresholds.",
       "Score histogram: normal flows pile up at 0 and attacks at 1; the dashed line is the threshold. The few overlaps are the errors in the confusion matrix.")}
</section>

<section id="s4"><h2><span class="n">4</span>Per attack family</h2>
<div class="grid2"><div class="card"><h3>Detection rate by class</h3><div id="c_cls" class="chart tall"></div></div>
<div class="card"><h3>Score distribution by class (L3/4 GAT) </h3><div id="c_box" class="chart tall"></div></div></div>
{notes(f"Easiest families: {lst(best)}.",
       f"Lowest detection rates: {lst(worst)}. Even the hardest family is caught at {min_rate:.1%}.",
       "Without TTL the weakest family drops most (see the orange bars), which shows where TTL carried information.",
       "The 'normal' row is the false-alarm rate per class.")}
</section>

<section id="s5"><h2><span class="n">5</span>Ablations: what does the model rely on?</h2>
<div class="grid2"><div class="card"><h3>Test results over seeds</h3>
<table><thead><tr><th>model</th><th>test F1 (mean ± sd)</th><th>test AUC (mean ± sd)</th><th>seeds</th></tr></thead><tbody>{seed_rows}</tbody></table>
<p class="foot">Same split, caps and training recipe for every row.</p></div>
<div class="card"><h3>F1 and AUC by variant</h3><div id="c_seed" class="chart"></div></div></div>
{notes(f"Stable across seeds: F1 {fmt(s_l34.get('f1_mean'), 4)} ± {fmt(s_l34.get('f1_std'), 4)}.",
       f"Graph vs no graph: a flow-only MLP is within {fmt(abs(d_mlp), 4)} F1 of the GAT. On UNSW-NB15 the per-flow features already separate the classes, so the host graph adds little here.",
       f"sttl/dttl are a known UNSW-NB15 shortcut. Removing them changes F1 by {fmt(d_ttl, 4)}, so the model does not just learn the TTL values.",
       "Be ready for the question 'why a graph then?': the graph is what lets the model use host-level context on networks where single flows are ambiguous; UNSW-NB15 is close to saturated by per-flow features.")}
</section>

{fusion_html}
<section id="s7"><h2><span class="n">7</span>Conclusions &amp; limitations</h2>
<div class="grid2"><div class="card"><h3>Conclusions</h3><ol>
<li>An L3/4 graph attention network detects UNSW-NB15 attacks with ROC-AUC {fmt(mB.get('roc_auc'), 4)} and F1 {fmt(mB.get('f1'), 4)}, stable across {len(s_l34.get('seeds', []))} seeds.</li>
<li>It does not depend on the TTL shortcut: without sttl/dttl F1 is {fmt(mB2.get('f1'), 4)}.</li>
<li>Every attack family is detected at ≥{min_rate:.1%}; the false-alarm rate on normal flows is {fmt(mB.get('fpr'), 4)}.</li>
<li>On this benchmark a flow-only MLP is as accurate, so the graph's value is not demonstrated by UNSW-NB15 alone.</li></ol></div>
<div class="card"><h3>Limitations</h3><ul>
<li>Class caps (100k normal, ≤20k per attack family) mean rates are at the capped base rate, not UNSW's raw ~88% normal share.</li>
<li>One dataset from a 2015 testbed; results on other networks are not shown here.</li>
<li>L3/4 only: UNSW-NB15 has no application-layer or service-call data.</li>
<li>Full-batch graphs on a 4 GB GPU limit how much of each split can be used at once.</li></ul></div></div>
</section>

<section id="s8"><h2><span class="n">A</span>Appendix: all figures</h2>
<p class="lead">Every PNG the pipeline produced for this model. Click an image to download it for slides.</p>{gallery}</section>'''

    return PAGE.replace('/*PLOTLY*/', get_plotlyjs()).replace('/*DATA*/', json.dumps(clean(D), separators=(',', ':'))) \
               .replace('<!--KPI-->', kpi_html).replace('<!--SECTIONS-->', sections) \
               .replace('<!--GEN-->', D['generated'])


PIPELINE_SVG = '''<svg class="pipe" viewBox="0 0 1100 110" role="img" aria-label="Pipeline from raw UNSW-NB15 to alerts">
<defs><marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0L10,5L0,10z" class="ah"/></marker></defs>
<rect x="10" y="30" width="160" height="50" rx="8"/><text x="90" y="52">UNSW-NB15 raw</text><text x="90" y="69" class="sm">4 CSVs, Argus flows</text>
<rect x="195" y="30" width="160" height="50" rx="8"/><text x="275" y="52">prepare_unsw.py</text><text x="275" y="69" class="sm">clean + blocked 6/2/2</text>
<rect x="380" y="30" width="160" height="50" rx="8"/><text x="460" y="52">netflows.csv</text><text x="460" y="69" class="sm">20 features + proto/state</text>
<rect x="565" y="30" width="160" height="50" rx="8"/><text x="645" y="52">flow ↔ host graph</text><text x="645" y="69" class="sm">per split</text>
<rect x="750" y="30" width="160" height="50" rx="8" class="mB"/><text x="830" y="52">L3/4 GAT</text><text x="830" y="69" class="sm">2 × GATv2, model_unsw.pt</text>
<rect x="935" y="30" width="155" height="50" rx="8"/><text x="1012" y="52">p_attack ≥ threshold</text><text x="1012" y="69" class="sm">alert</text>
<path d="M170,55H193M355,55H378M540,55H563M725,55H748M910,55H933" class="ed" marker-end="url(#ar)"/>
</svg>'''


PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Thesis results: L3/4 GAT intrusion detection on UNSW-NB15</title>
<style>
:root{color-scheme:light;--bg:#f7f7f5;--s1:#ffffff;--s2:#f0f0ee;--t1:#191919;--t2:#666666;--bd:#e3e3e0;--grid:#ececea;
--B:#257de0;--B2:#f47230;--C:#00b894;--mlp:#999999;--norm:#999999;--atk:#e76f51;--acc:#257de0}
:root[data-theme=dark]{color-scheme:dark;--bg:#111111;--s1:#191919;--s2:#222222;--t1:#efefef;--t2:#9c9c9c;--bd:#2e2e2e;--grid:#2a2a2a;
--B:#338ced;--B2:#e76624;--C:#1bc9a4;--mlp:#8a8a8a;--norm:#8a8a8a;--atk:#eb6263;--acc:#338ced}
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
.chart{height:340px;width:100%}.chart.tall{height:480px}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{padding:6px 8px;border-bottom:1px solid var(--bd);text-align:left}th{color:var(--t2);font-weight:500}
td.num{text-align:right;font-variant-numeric:tabular-nums}.sw{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:7px}
.sB{background:var(--B)}.sB2{background:var(--B2)}.sC{background:var(--C)}.sl34{background:var(--B)}.sl7{background:var(--B2)}.sfused{background:var(--C)}.foot{color:var(--t2);font-size:12.5px;margin:8px 0 0}
.seg{display:inline-flex;border:1px solid var(--bd);border-radius:7px;overflow:hidden;font-weight:400}.seg button{background:transparent;border:0;color:var(--t2);padding:3px 10px;cursor:pointer;font:inherit;font-size:12.5px}
.seg button.on{background:var(--s2);color:var(--t1)}
details.notes{background:var(--s2);border-radius:8px;padding:8px 14px;margin:12px 0}details.notes summary{cursor:pointer;color:var(--t2);font-size:13.5px}details.notes li{margin:4px 0}
.pipe{width:100%;height:auto;background:var(--s1);border:1px solid var(--bd);border-radius:10px;padding:10px}
.pipe rect{fill:var(--s2);stroke:var(--bd)}.pipe rect.mB{stroke:var(--B);stroke-width:2}
.pipe text{fill:var(--t1);font-size:13px;text-anchor:middle}.pipe text.sm{fill:var(--t2);font-size:11px}
.pipe .ed{fill:none;stroke:var(--t2);stroke-width:1.5}.pipe .ah{fill:var(--t2)}
.gal{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}figure{margin:0;background:var(--s1);border:1px solid var(--bd);border-radius:8px;padding:8px}
figure img{width:100%;background:#fff;border-radius:4px}figcaption{font-size:11.5px;color:var(--t2);word-break:break-all;margin-top:4px}
code{font-size:12.5px}@media print{nav,.seg,button{display:none}details.notes{display:none}section{break-inside:avoid}}
</style><script>/*PLOTLY*/</script></head><body>
<header><h1>Detecting network attacks with an L3/4 graph attention network on UNSW-NB15</h1>
<p class="sub">Flow ↔ host GATv2 trained on the UNSW-NB15 benchmark, evaluated on a held-out temporal split.
Generated <!--GEN--> from the pipeline outputs.</p><div class="kpis"><!--KPI--></div></header>
<nav><div class="in"><a href="#s1">1 Data</a><a href="#s2">2 Model</a><a href="#s3">3 Results</a><a href="#s4">4 Per family</a>
<a href="#s5">5 Ablations</a><a href="#s6">6 Cross-view</a><a href="#s7">7 Conclusions</a><a href="#s8">Appendix</a><span class="sp"></span><button class="tg" id="theme">Toggle dark</button></div></nav>
<main><!--SECTIONS--></main>
<script>
const D=/*DATA*/;
const MODELS=[['B','L3/4 GAT'],['B2','L3/4 GAT without TTL']].filter(([k])=>D.res[k]);
const state={cm:'B',hist:'B'};
const css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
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

function curves(kind){const tr=MODELS.flatMap(([k,n])=>{const r=D.res[k];const c=r[kind];const auc=kind==='roc'?r.m.roc_auc:r.m.pr_auc;
  const op=kind==='roc'?[r.op.fpr,r.op.tpr]:[r.op.tpr,r.op.prec];
  return [{type:'scatter',mode:'lines',name:`${n} (${kind==='roc'?'AUC':'AP'} ${auc.toFixed(4)})`,x:c.x,y:c.y,line:{color:mcol(k),width:2},legendgroup:k,
   hovertemplate:(kind==='roc'?'FPR %{x:.4f}<br>TPR %{y:.4f}':'recall %{x:.4f}<br>precision %{y:.4f}')+'<extra>'+n+'</extra>'},
   {type:'scatter',mode:'markers',x:[op[0]],y:[op[1]],marker:{size:11,color:mcol(k),line:{color:css('--s1'),width:2}},legendgroup:k,showlegend:false,
   hovertemplate:'operating point<br>%{x:.4f}, %{y:.4f}<extra>'+n+'</extra>'}]});
 if(kind==='roc')tr.push({type:'scatter',mode:'lines',x:[0,1],y:[0,1],line:{dash:'dash',color:css('--t2'),width:1},showlegend:false,hoverinfo:'skip'});
 P('c_'+kind,tr,{xaxis:{range:kind==='roc'?[0,0.1]:[0,1.01],title:kind==='roc'?'false positive rate':'recall',gridcolor:css('--grid')},yaxis:{range:kind==='roc'?[0,1.02]:[0.8,1.005],title:kind==='roc'?'true positive rate':'precision',gridcolor:css('--grid')},legend:{orientation:'h',y:1.16,x:0,font:{size:11}},margin:{l:56,r:16,t:34,b:44}})}
function classBars(){const labs=labsOf(Object.assign({},...MODELS.map(([k])=>D.res[k].per_class)));
 P('c_cls',MODELS.map(([k,n])=>{const pc=D.res[k].per_class;return {type:'bar',orientation:'h',name:n,y:labs.map(l=>`${l} (n=${(pc[l]||{}).n||0})`),x:labs.map(l=>(pc[l]||{}).rate||0),
  marker:{color:mcol(k)},hovertemplate:n+'<br>%{y}: %{x:.4f}<extra></extra>',texttemplate:'%{x:.2f}',textposition:'outside',textfont:{size:9.5,color:css('--t2')},cliponaxis:false}}),
  {barmode:'group',xaxis:{range:[0,1.12],title:'alert rate (detection for attacks, false alarm for normal)',gridcolor:css('--grid')},yaxis:{autorange:'reversed'},legend:{orientation:'h',y:-0.12,x:0,font:{size:11}},margin:{l:150,r:16,t:10,b:70}})}
function scoreBox(){const b=D.res.B.box;const labs=labsOf(b);const th=(D.ckpt.B||{}).threshold;
 P('c_box',[{type:'box',orientation:'h',y:labs.map(l=>`${l} (n=${b[l].n})`),lowerfence:labs.map(l=>b[l].q[0]),q1:labs.map(l=>b[l].q[1]),median:labs.map(l=>b[l].q[2]),
  q3:labs.map(l=>b[l].q[3]),upperfence:labs.map(l=>b[l].q[4]),marker:{color:mcol('B')},line:{color:mcol('B'),width:1.5},fillcolor:'rgba(37,125,224,.25)',name:'p_attack',hoverinfo:'x+y'}],
  {xaxis:{range:[-0.02,1.02],title:'p_attack (box = 25–75%, whiskers = 5–95%; dashed = threshold)',gridcolor:css('--grid')},yaxis:{autorange:'reversed'},showlegend:false,margin:{l:150,r:16,t:10,b:48},
  shapes:th==null?[]:[{type:'line',x0:th,x1:th,yref:'paper',y0:0,y1:1,line:{dash:'dash',color:css('--t2'),width:1}}]})}
function cm(){const k=state.cm;const n=MODELS.find(m=>m[0]===k)[1];const c=D.res[k].cm;const z=c.map(r=>{const t=r[0]+r[1]||1;return r.map(v=>v/t)});
 P('c_cm',[{type:'heatmap',z,x:['predicted normal','predicted attack'],y:['true normal','true attack'],zmin:0,zmax:1,colorscale:[[0,css('--s2')],[1,mcol(k)]],showscale:false,
  text:z.map((r,a)=>r.map((v,b)=>`${v.toFixed(4)}<br>(${c[a][b].toLocaleString()})`)),texttemplate:'%{text}',textfont:{size:14},hovertemplate:n+'<br>%{y} → %{x}: %{z:.4f}<extra></extra>'}],
  {yaxis:{autorange:'reversed'},margin:{l:90,r:10,t:10,b:40}})}
function hist(){const k=state.hist;const h=D.res[k].hist;const mid=h.edges.slice(0,-1).map((e,j)=>(e+h.edges[j+1])/2);const th=(D.ckpt[k]||{}).threshold;
 P('c_hist',[{type:'bar',x:mid,y:h.normal,name:'true normal',marker:{color:css('--norm')},opacity:.7,hovertemplate:'p %{x:.3f}: %{y:,}<extra>normal</extra>'},
  {type:'bar',x:mid,y:h.attack,name:'true attack',marker:{color:css('--atk')},opacity:.7,hovertemplate:'p %{x:.3f}: %{y:,}<extra>attack</extra>'}],
  {barmode:'overlay',bargap:0,xaxis:{range:[0,1],title:'p_attack',gridcolor:css('--grid')},yaxis:{type:'log',title:'flows (log)',gridcolor:css('--grid')},
   shapes:th==null?[]:[{type:'line',x0:th,x1:th,yref:'paper',y0:0,y1:1,line:{dash:'dash',color:css('--t1'),width:1}}]})}
function seedBars(){const rows=[['L3/4 GAT','l34',mcol('B')],['MLP (no graph)','mlp',mcol('mlp')],['GAT without TTL','l34_nottl',mcol('B2')]].filter(r=>D.seeds[r[1]]);
 P('c_seed',['f1','auc'].map(m=>({type:'bar',name:m==='f1'?'test F1':'test ROC-AUC',x:rows.map(r=>r[0]),y:rows.map(r=>D.seeds[r[1]][m+'_mean']),
  error_y:{type:'data',array:rows.map(r=>D.seeds[r[1]][m+'_std']),color:css('--t2'),thickness:1.2},marker:{color:m==='f1'?mcol('B'):css('--t2')},
  hovertemplate:'%{x}: %{y:.4f}<extra>'+(m==='f1'?'F1':'AUC')+'</extra>'})),{barmode:'group',yaxis:{range:[0.95,1.0],title:'mean ± sd over seeds',gridcolor:css('--grid')},margin:{l:56,r:10,t:30,b:30}})}

const FCOL={l34:'--B',l7:'--B2',fused:'--C'};
function fbars(){const F=D.fusion,M=[['f1','F1'],['precision','Precision'],['recall','Recall'],['roc_auc','ROC-AUC'],['pr_auc','PR-AUC'],['fpr','FPR↓']];
 P('c_fbars',F.views.map(v=>({type:'bar',name:v.name,x:M.map(m=>m[1]),y:M.map(m=>F.res[v.key].m[m[0]]??0),marker:{color:css(FCOL[v.key])},
  texttemplate:'%{y:.2f}',textposition:'outside',textfont:{size:9,color:css('--t2')},cliponaxis:false,hovertemplate:v.name+'<br>%{x}: %{y:.3f}<extra></extra>'})),
  {barmode:'group',yaxis:{range:[0,1.12],title:'score',gridcolor:css('--grid')},legend:{orientation:'h',y:-0.18,font:{size:10}},margin:{l:48,r:12,t:10,b:76}})}
function froc(){const F=D.fusion,tr=F.views.flatMap(v=>{const r=F.res[v.key];return [
  {type:'scatter',mode:'lines',name:`${v.name} (AUC ${f3(r.m.roc_auc)})`,x:r.roc.x,y:r.roc.y,line:{color:css(FCOL[v.key]),width:2},legendgroup:v.key,hovertemplate:'FPR %{x:.3f}<br>TPR %{y:.3f}<extra>'+v.name+'</extra>'},
  {type:'scatter',mode:'markers',x:[r.op.fpr],y:[r.op.tpr],marker:{size:9,color:css(FCOL[v.key]),line:{color:css('--s1'),width:2}},legendgroup:v.key,showlegend:false,hoverinfo:'skip'}]});
 tr.push({type:'scatter',mode:'lines',x:[0,1],y:[0,1],line:{dash:'dash',color:css('--t2'),width:1},showlegend:false,hoverinfo:'skip'});
 P('c_froc',tr,{xaxis:{range:[0,1.01],title:'false positive rate',gridcolor:css('--grid')},yaxis:{range:[0,1.02],title:'true positive rate',gridcolor:css('--grid')},legend:{orientation:'h',y:1.16,font:{size:10}},margin:{l:52,r:12,t:34,b:44}})}
function fcls(){const pc=D.fusion.per_class;if(!pc.length)return;const labs=pc.map(r=>`${r.attack_class} (n=${r.n})`);
 P('c_fcls',[{type:'bar',orientation:'h',name:'fused detected',y:labs,x:pc.map(r=>r.detected),marker:{color:css('--C')},texttemplate:'%{x:.2f}',textposition:'outside',textfont:{size:9,color:css('--t2')},cliponaxis:false,hovertemplate:'%{y}<br>fused %{x:.2f}<extra></extra>'},
  {type:'bar',orientation:'h',name:'L3/4 coverage',y:labs,x:pc.map(r=>r.l34_cov),marker:{color:css('--B')},opacity:.5,hovertemplate:'%{y}<br>L3/4 cov %{x:.2f}<extra></extra>'},
  {type:'bar',orientation:'h',name:'L7 coverage',y:labs,x:pc.map(r=>r.l7_cov),marker:{color:css('--B2')},opacity:.5,hovertemplate:'%{y}<br>L7 cov %{x:.2f}<extra></extra>'}],
  {barmode:'group',xaxis:{range:[0,1.14],title:'rate',gridcolor:css('--grid')},yaxis:{autorange:'reversed'},legend:{orientation:'h',y:-0.08,font:{size:10}},margin:{l:150,r:12,t:10,b:60}})}
function segs(){document.querySelectorAll('.seg').forEach(el=>{const t=el.dataset.target;el.innerHTML='';MODELS.forEach(([k,n])=>{const b=document.createElement('button');b.textContent=n;
 b.className=state[t]===k?'on':'';b.onclick=()=>{state[t]=k;segs();draw[t]()};el.appendChild(b)})})}
const draw={cm,hist};
function all(){makeup('c_mk',D.data);curves('roc');curves('pr');cm();hist();classBars();scoreBox();seedBars();if(D.fusion){fbars();froc();fcls()}}
const root=document.documentElement;const saved=localStorage.getItem('thesis-theme');
root.dataset.theme=saved||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light');
document.getElementById('theme').onclick=()=>{root.dataset.theme=root.dataset.theme==='dark'?'light':'dark';localStorage.setItem('thesis-theme',root.dataset.theme);all()};
segs();all();
</script></body></html>'''


def main():
    D, gal = collect()
    out = os.path.join(HERE, 'index.html')
    with open(out, 'w') as f:
        f.write(build_html(D, gal))
    print(f'wrote {out} ({os.path.getsize(out) / 1e6:.1f} MB)')


if __name__ == '__main__':
    main()

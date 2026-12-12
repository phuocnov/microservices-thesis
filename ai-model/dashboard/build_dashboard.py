"""
Build the offline thesis dashboard for the MAIN method: a decoupled CROSS-VIEW detector that late-fuses
an L3/4 host GAT and an L7 payload GAT, compared against the two standalone single-view models.
  ->  ai-model/dashboard/index.html

  L3/4 only   standalone L3/4 host GAT           model_l34.pt   (two_view_hetero_gat.py --views l34)
  L7 only     standalone L7 payload GAT, CSIC    model_l7.pt    (l7/l7_payload_gat.py, cross-domain)
  cross-view  logistic-stack late fusion          (L3/4 ⊕ L7)   (l7/fuse.py)   <-- the main detector

Reads ONLY existing outputs (never retrains), all produced by the l7/ pipeline:
  ab_results/fusion_buckets.csv    per (client,window) bucket: y, attack_class, p/alert per view + fused
  ab_results/fusion_by_class.csv   per-attack-family fused detection + L3/4 / L7 coverage
  ab_results/logs/train_{l7,cluster_l34}.log   per-model in-domain seed stability
  l7/data/*/requests_l7.csv        CSIC-2010 (external L7 training set) class makeup
  model_l34.pt / model_l7.pt       thresholds / val scores
  ab_results/{fusion.png,abc_auc.png}, ab_results/views/*/*.png   appendix gallery

(The UNSW-NB15 A/B cross-test lives in build_dashboard_ab.py -> index_ab.html.)
Charts are Plotly with plotly.js INLINED, so the file works offline (defense room).
  .venv/bin/python dashboard/build_dashboard.py            # -> dashboard/index.html
"""
import base64, datetime, glob, html, json, os, re, sys
import numpy as np
import pandas as pd
from sklearn.metrics import (average_precision_score, confusion_matrix, precision_recall_curve,
                             roc_auc_score, roc_curve)

HERE = os.path.dirname(os.path.abspath(__file__))
AI = os.path.dirname(HERE)
sys.path.insert(0, AI); sys.path.insert(0, os.path.join(AI, 'l7'))
import two_view_hetero_gat as tv     # noqa: E402
import l7_payload_gat as lp          # noqa: E402
from plotly.offline import get_plotlyjs   # noqa: E402

AB = os.path.join(AI, 'ab_results')
FVIEWS = [('l34', 'L3/4 only (standalone)'), ('l7', 'L7 only — CSIC, cross-domain'),
          ('fused', 'Cross-view: L3/4 ⊕ L7 (fused)')]
FCOLS = {'l34': ('p_l34_max', 'alert_l34'), 'l7': ('p_l7_max', 'alert_l7'),
         'fused': ('p_fused_stack', 'alert_fused_stack')}


# ----------------------------------------------------------------------------- helpers
def clean(o):
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return clean(o.tolist())
    if isinstance(o, (np.floating, float)):
        return None if (o is None or not np.isfinite(o)) else round(float(o), 6)
    if isinstance(o, np.integer):
        return int(o)
    return o


def thin(*arrs, n=300):
    k = len(arrs[0])
    if k <= n:
        return [np.asarray(a) for a in arrs]
    idx = np.unique(np.linspace(0, k - 1, n).astype(int))
    return [np.asarray(a)[idx] for a in arrs]


def img64(path):
    return 'data:image/png;base64,' + base64.b64encode(open(path, 'rb').read()).decode()


def label_counts(path):
    return pd.read_csv(path, usecols=['label'])['label'].fillna('normal').astype(str).str.strip().value_counts().to_dict()


def count_rows(path):
    with open(path, 'rb') as f:
        return max(sum(1 for _ in f) - 1, 0)


def parse_seedlog(path):
    if not os.path.exists(path):
        return None
    txt = open(path).read()
    seeds = [dict(seed=int(s), f1=float(f), auc=float(a))
             for s, f, a in re.findall(r'seed (\d+): test F1 ([\d.]+) \| AUC ([\d.]+)', txt)]
    m = re.search(r'mean over (\d+) seeds: F1 ([\d.]+) \+- ([\d.]+) \| AUC ([\d.]+) \+- ([\d.]+)', txt)
    if not seeds and not m:
        return None
    d = dict(seeds=seeds)
    if m:
        d.update(n=int(m.group(1)), f1_mean=float(m.group(2)), f1_std=float(m.group(3)),
                 auc_mean=float(m.group(4)), auc_std=float(m.group(5)))
    elif seeds:
        f1 = np.array([s['f1'] for s in seeds]); au = np.array([s['auc'] for s in seeds])
        d.update(n=len(seeds), f1_mean=f1.mean(), f1_std=f1.std(), auc_mean=au.mean(), auc_std=au.std())
    return d


def fusion_data():
    """Per-view metrics + ROC + score histogram + confusion from ab_results/fusion_buckets.csv,
    plus per-attack-family coverage from fusion_by_class.csv. None if the fusion run hasn't happened."""
    bpath = os.path.join(AB, 'fusion_buckets.csv')
    if not os.path.exists(bpath):
        return None
    df = pd.read_csv(bpath)
    y = df['y'].astype(int).values
    bins = np.linspace(0, 1, 41)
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
                      cm=[[int(tn), int(fp)], [int(fn), int(tp)]],
                      hist=dict(edges=bins, normal=np.histogram(p[y == 0], bins)[0],
                                attack=np.histogram(p[y == 1], bins)[0]))
    bc = os.path.join(AB, 'fusion_by_class.csv')
    per = pd.read_csv(bc).to_dict('records') if os.path.exists(bc) else []
    best = max(res['l34']['m']['f1'], res['l7']['m']['f1'])
    return dict(views=[{'key': k, 'name': n} for k, n in FVIEWS], res=res, per_class=per,
                n_buckets=int(len(df)), n_attack=int(y.sum()), f1_lift=res['fused']['m']['f1'] - best)


# ----------------------------------------------------------------------------- collect
def collect():
    D = {'generated': datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}

    print('checkpoints')
    ck = {}
    if os.path.exists(os.path.join(AI, 'model_l34.pt')):
        c = tv.load_checkpoint(os.path.join(AI, 'model_l34.pt'))
        ck['l34'] = dict(file='model_l34.pt', threshold=c['threshold'], val=c['val_score'],
                         seed=c.get('best_seed'), detail=f"{len(c['feat']['num'])} Argus features, flow↔host GATv2")
    if os.path.exists(os.path.join(AI, 'model_l7.pt')):
        c = lp.load_checkpoint(os.path.join(AI, 'model_l7.pt'))
        ck['l7'] = dict(file='model_l7.pt', threshold=c['threshold'], val=c['val_score'],
                        seed=c.get('best_seed'),
                        detail=f"{c['layers']}×GATv2, {c['hash_buckets']} hash buckets, request-token graph")
    D['ckpt'] = ck

    print('training stability (in-domain)')
    D['train'] = {'l34': parse_seedlog(os.path.join(AB, 'logs', 'train_cluster_l34.log')),
                  'l7': parse_seedlog(os.path.join(AB, 'logs', 'train_l7.log'))}

    print('CSIC makeup')
    D['csic'] = {}
    for split in ('train', 'val', 'test'):
        p = os.path.join(AI, 'l7', 'data', split, 'requests_l7.csv')
        if os.path.exists(p):
            D['csic'][split] = label_counts(p)

    print('cluster test session')
    sess = [os.path.dirname(os.path.dirname(p)) for p in
            sorted(glob.glob(os.path.join(AI, 'session_test_*', 'dataset', 'netflows.csv')))]
    D['cluster'] = None
    if sess:
        s = sess[-1]
        nf, rq = os.path.join(s, 'dataset', 'netflows.csv'), os.path.join(s, 'dataset', 'requests.csv')
        D['cluster'] = dict(name=os.path.basename(s), n_netflows=count_rows(nf),
                            n_requests=count_rows(rq) if os.path.exists(rq) else 0)

    print('cross-view fusion')
    D['fusion'] = fusion_data()

    print('images')
    groups = [('Fusion summary figures',
               [p for p in (os.path.join(AB, 'fusion.png'), os.path.join(AB, 'abc_auc.png')) if os.path.exists(p)]),
              ('Per-view explanations (method-A view sweep, if present)',
               sorted(glob.glob(os.path.join(AB, 'views', '*', '*.png'))))]
    gal = [dict(group=g, items=[dict(name=os.path.relpath(f, AI), src=img64(f)) for f in files])
           for g, files in groups if files]
    return D, gal


# ----------------------------------------------------------------------------- page
def fmt(x, d=3):
    return '–' if x is None else f'{x:.{d}f}'


def build_html(D, gal):
    F = D.get('fusion')
    ck, tr = D['ckpt'], D['train']
    if not F:
        fm = l34m = l7m = {}
    else:
        fm, l34m, l7m = F['res']['fused']['m'], F['res']['l34']['m'], F['res']['l7']['m']
    n_fam = len(F['per_class']) if F else 0

    def notes(*items):
        return ('<details class="notes"><summary>Presenter notes</summary><ul>' +
                ''.join(f'<li>{i}</li>' for i in items) + '</ul></details>')

    kpis = [('Cross-view F1 (bucket)', fmt(fm.get('f1'), 3),
             f'+{fmt(F["f1_lift"], 3) if F else "–"} over the best single view'),
            ('Cross-view ROC-AUC', fmt(fm.get('roc_auc'), 3), 'bucket level'),
            ('Recall · false-alarm', f'{fmt(fm.get("recall"))} · {fmt(fm.get("fpr"), 3)}',
             f'L3/4-only FPR {fmt(l34m.get("fpr"), 3)} · L7-only {fmt(l7m.get("fpr"), 3)}'),
            ('Buckets scored', f'{F["n_buckets"]:,}' if F else '–',
             f'{F["n_attack"] if F else 0} attack across {n_fam} families')]
    kpi_html = ''.join(f'<div class="kpi"><div class="kl">{a}</div><div class="kv">{b}</div><div class="ks">{c}</div></div>'
                       for a, b, c in kpis)

    VC = {'l34': 'B', 'l7': 'B2', 'fused': 'C'}
    fmets = [('f1', 'F1'), ('precision', 'precision'), ('recall', 'recall'), ('fpr', 'FPR'),
             ('roc_auc', 'ROC-AUC'), ('pr_auc', 'PR-AUC')]
    mrows = crows = ''
    if F:
        mrows = ''.join(f'<tr><td><span class="sw s{VC[v["key"]]}"></span>{html.escape(v["name"])}</td>' +
                        ''.join(f'<td class="num">{fmt(F["res"][v["key"]]["m"][x], 4)}</td>' for x, _ in fmets) + '</tr>'
                        for v in F['views'])
        crows = ''.join(f'<tr><td>{html.escape(v["name"])}</td>' +
                        ''.join(f'<td class="num">{F["res"][v["key"]]["cm"][a][b]:,}</td>'
                                for a, b in ((0, 0), (0, 1), (1, 0), (1, 1))) + '</tr>'
                        for v in F['views'])

    ck_rows = ''.join(
        f'<tr><td><span class="sw s{VC[k]}"></span>{dict(FVIEWS)[k]}</td><td><code>{c["file"]}</code></td>'
        f'<td>{c["detail"]}</td><td class="num">{fmt(c["threshold"])}</td><td class="num">{fmt(c["val"], 4)}</td>'
        f'<td class="num">{c["seed"]}</td></tr>' for k, c in ck.items())

    def csic_row(s):
        d = D['csic'].get(s, {})
        return (f'<tr><td>{s}</td><td class="num">{sum(d.values()):,}</td><td class="num">{d.get("normal", 0):,}</td>'
                f'<td class="num">{d.get("attack", 0):,}</td></tr>') if d else ''
    csic_rows = ''.join(csic_row(s) for s in ('train', 'val', 'test'))
    cl = D.get('cluster') or {}

    seed_rows = ''.join(
        f'<tr><td>{n}</td><td class="num">{fmt((s or {}).get("f1_mean"), 4)} ± {fmt((s or {}).get("f1_std"), 4)}</td>'
        f'<td class="num">{fmt((s or {}).get("auc_mean"), 4)} ± {fmt((s or {}).get("auc_std"), 4)}</td>'
        f'<td class="num">{len((s or {}).get("seeds", []))}</td></tr>'
        for n, s in (('L3/4 GAT (cluster netflows, in-domain)', tr.get('l34')),
                     ('L7 payload GAT (CSIC, in-domain)', tr.get('l7'))) if s)

    gallery = ''.join(
        f'<h3>{html.escape(grp["group"])}</h3><div class="gal">' +
        ''.join(f'<figure><a href="{it["src"]}" download="{os.path.basename(it["name"])}"><img loading="lazy" src="{it["src"]}" alt=""></a>'
                f'<figcaption>{html.escape(it["name"])}</figcaption></figure>' for it in grp['items']) + '</div>'
        for grp in gal if grp['items'])
    gallery_html = gallery or '<p class="foot">no figures found</p>'

    sections = f'''
<section id="s1"><h2><span class="n">1</span>Setup: one attacker, two independent views</h2>
<p class="lead">The target is the Online-Boutique + Istio cluster; the attacker runs a 12-technique suite. Every
flow is seen through <b>two independent sensors</b> — packet-level <b>L3/4</b> (Argus netflows) and application-level
<b>L7</b> (HTTP request content). Each feeds its own graph attention network; a late-fusion stack combines their
scores per <b>(client-IP, 60&nbsp;s window)</b>. The L7 model is trained on the external <b>CSIC-2010</b> web-attack
dataset and applied cross-domain, so the two views share no training data.</p>
{PIPELINE_SVG}
<div class="grid2"><div class="card"><h3>Evaluation buckets, by attack family</h3><div id="c_fam" class="chart tall"></div></div>
<div class="card"><h3>What is scored</h3>
<table><tbody>
<tr><td>cluster test session</td><td class="num">{cl.get("name", "–")}</td></tr>
<tr><td>L3/4 flows (netflows.csv)</td><td class="num">{cl.get("n_netflows", 0):,}</td></tr>
<tr><td>L7 requests (requests.csv)</td><td class="num">{cl.get("n_requests", 0):,}</td></tr>
<tr><td>(client, 60&nbsp;s) buckets</td><td class="num">{F["n_buckets"]:,}{"" if F else ""}</td></tr>
<tr><td>attack buckets · families</td><td class="num">{F["n_attack"] if F else 0} · {n_fam}</td></tr>
</tbody></table>
<h3 style="margin-top:14px">External L7 training set (CSIC-2010)</h3>
<table><thead><tr><th>split</th><th>requests</th><th>normal</th><th>attack</th></tr></thead><tbody>{csic_rows}</tbody></table>
<p class="foot">CSIC-2010 is a different web application, so the L7 model is a genuinely independent, cross-domain
source — its transfer to this cluster is content-specific (it fires on injection-style requests).</p></div></div>
{notes("Two sensors, no shared training data: L3/4 from Argus packet flows on the node; L7 from HTTP request content learned on CSIC-2010.",
       "Fusion granularity is the (client-IP, 60 s window) bucket, not an exact per-flow join — requests.csv and netflows.csv are independent captures.",
       "A bucket is ground-truth attack if any flow or request in it is labelled attack.")}
</section>

<section id="s2"><h2><span class="n">2</span>Method: two single-view GATs + a late-fusion stack</h2>
<p class="lead">Each view is a standalone detector; the cross-view detector is a logistic stack over their per-bucket
scores (max and mean of each view, plus which views saw the bucket), with its threshold tuned on the validation
session. The stack is the main method — it keeps the L3/4 view's recall and borrows the L7 view's precision.</p>
<div class="card"><table><thead><tr><th>component</th><th>graph</th><th>trained on</th></tr></thead><tbody>
<tr><td><span class="sw sB"></span>L3/4 host GAT</td><td>flow ↔ host (GATv2), 20 Argus features + proto/state</td><td>cluster netflows (<code>--views l34</code>)</td></tr>
<tr><td><span class="sw sB2"></span>L7 payload GAT</td><td>per-request token graph (method · path · query · hashing-trick + char stats)</td><td>CSIC-2010, applied cross-domain (<code>user_agent</code> excluded — it is the label oracle)</td></tr>
<tr><td><span class="sw sC"></span>cross-view stack</td><td>logistic regression over [p_l34 max/mean, p_l7 max/mean, has_l34, has_l7] per (client, 60&nbsp;s window)</td><td>val session (threshold = best val F1)</td></tr>
</tbody></table></div>
<div class="card"><h3>Saved checkpoints</h3><table><thead><tr><th>model</th><th>file</th><th>detail</th><th>threshold</th><th>val score</th><th>best seed</th></tr></thead><tbody>{ck_rows}</tbody></table></div>
{notes("The stack is deliberately simple and auditable: six features, one logistic layer, one tuned threshold.",
       "L3/4 and L7 scores are aggregated to the bucket by max (alert-y) and mean before stacking.")}
</section>

<section id="s3"><h2><span class="n">3</span>Results: cross-view vs the two standalone views</h2>
<div class="card"><table><thead><tr><th>view</th><th>F1</th><th>precision</th><th>recall</th><th>FPR</th><th>ROC-AUC</th><th>PR-AUC</th></tr></thead><tbody>{mrows}</tbody></table>
<p class="foot">Bucket level, test session. The fused stack is the main detector; the first two rows are each view alone.</p></div>
<div class="grid2"><div class="card"><h3>Detection metrics</h3><div id="c_fbars" class="chart"></div></div>
<div class="card"><h3>ROC (bucket level)</h3><div id="c_froc" class="chart"></div></div></div>
<div class="grid2"><div class="card"><h3>Confusion matrix <span class="seg" data-target="cm"></span></h3><div id="c_fcm" class="chart"></div></div>
<div class="card"><h3>Score separation <span class="seg" data-target="hist"></span></h3><div id="c_fhist" class="chart"></div></div></div>
<div class="card"><h3>Confusion counts (TN / FP / FN / TP)</h3><table><thead><tr><th>view</th><th>TN</th><th>FP</th><th>FN</th><th>TP</th></tr></thead><tbody>{crows}</tbody></table></div>
{notes(f"Cross-view F1 {fmt(fm.get('f1'))} beats the best single view by {fmt(F['f1_lift']) if F else '–'}, at recall {fmt(fm.get('recall'))} and false-alarm {fmt(fm.get('fpr'))}.",
       f"The L7 view alone is high-precision but low-recall (FPR {fmt(l7m.get('fpr'))}); the L3/4 view alone is high-recall but noisy (FPR {fmt(l34m.get('fpr'))}). The stack takes the best of both.",
       "Dots on the ROC are each detector's operating point at its threshold.")}
</section>

<section id="s4"><h2><span class="n">4</span>Per attack family: complementary coverage</h2>
<div class="card"><h3>Fused detection, with L3/4 and L7 coverage per family</h3><div id="c_fcls" class="chart tall"></div></div>
{notes("Content attacks (injection, fuzzing) carry L7 coverage; volumetric attacks (floods, scan) rely on the L3/4 view.",
       "The fused bar is the detection rate of the main cross-view detector; the two faint bars show which view saw each family.")}
</section>

<section id="s5"><h2><span class="n">5</span>Single-view training stability (in-domain)</h2>
<div class="grid2"><div class="card"><h3>Per-model seed results</h3>
<table><thead><tr><th>model</th><th>test F1 (mean ± sd)</th><th>test AUC (mean ± sd)</th><th>seeds</th></tr></thead><tbody>{seed_rows}</tbody></table>
<p class="foot">Each view's own in-domain test (L3/4 on cluster netflows, L7 on CSIC) — a sanity check that the
single-view models are well-trained before fusion. Not the bucket-level cross-view numbers above.</p></div>
<div class="card"><h3>F1 and AUC by view</h3><div id="c_seed" class="chart"></div></div></div>
</section>

<section id="s6"><h2><span class="n">6</span>Conclusions &amp; limitations</h2>
<div class="grid2"><div class="card"><h3>Conclusions</h3><ol>
<li>The cross-view late fusion is the strongest detector: bucket F1 {fmt(fm.get('f1'))} / ROC-AUC {fmt(fm.get('roc_auc'))}, beating the better single view by {fmt(F['f1_lift']) if F else '–'} F1.</li>
<li>It is complementary by construction: the L7 content view catches injection/fuzzing, the L3/4 view catches volumetric floods/scans.</li>
<li>False alarms drop from FPR {fmt(l34m.get('fpr'))} (L3/4 alone) to {fmt(fm.get('fpr'))} (fused), at recall {fmt(fm.get('recall'))}.</li>
<li>The L7 view is an independent external source (CSIC-2010) and still transfers, with high precision on content attacks.</li></ol></div>
<div class="card"><h3>Limitations</h3><ul>
<li>Bucket-level evaluation on a single cluster capture; {F["n_attack"] if F else 0} attack buckets means the metrics are directionally clear but noisy.</li>
<li>Cross-domain L7 transfer is content-specific — strong on injection, weak on volumetric (that is the L3/4 view's job).</li>
<li>Envoy logs carry no request body, so body-only web attacks are not visible cluster-side.</li>
<li>The CSIC-2010 copy used here is a mirror with a reduced anomalous set; the official host was unreachable.</li></ul></div></div>
</section>

<section id="s7"><h2><span class="n">A</span>Appendix: all figures</h2>
<p class="lead">Figures produced by the fusion pipeline. Click an image to download it for slides.</p>{gallery_html}</section>'''

    return (PAGE.replace('/*PLOTLY*/', get_plotlyjs())
            .replace('/*DATA*/', json.dumps(clean(D), separators=(',', ':')))
            .replace('<!--KPI-->', kpi_html).replace('<!--SECTIONS-->', sections)
            .replace('<!--GEN-->', D['generated']))


PIPELINE_SVG = '''<svg class="pipe" viewBox="0 0 1120 170" role="img" aria-label="Cross-view pipeline">
<defs><marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0L10,5L0,10z" class="ah"/></marker></defs>
<rect x="10" y="60" width="150" height="50" rx="8"/><text x="85" y="82">cluster capture</text><text x="85" y="99" class="sm">Online Boutique + Istio</text>
<rect x="210" y="12" width="165" height="46" rx="8"/><text x="292" y="33">netflows.csv</text><text x="292" y="49" class="sm">Argus L3/4 flows</text>
<rect x="210" y="112" width="165" height="46" rx="8"/><text x="292" y="133">requests.csv</text><text x="292" y="149" class="sm">HTTP L7 content</text>
<rect x="420" y="12" width="175" height="46" rx="8" class="mB"/><text x="507" y="33">L3/4 host GAT</text><text x="507" y="49" class="sm">model_l34.pt</text>
<rect x="420" y="112" width="175" height="46" rx="8" class="mB2"/><text x="507" y="133">L7 payload GAT</text><text x="507" y="149" class="sm">model_l7.pt · CSIC-2010</text>
<rect x="650" y="12" width="110" height="46" rx="8"/><text x="705" y="38">p_l34</text>
<rect x="650" y="112" width="110" height="46" rx="8"/><text x="705" y="138">p_l7</text>
<rect x="810" y="60" width="150" height="50" rx="8" class="mC"/><text x="885" y="82">fusion stack</text><text x="885" y="99" class="sm">(client, 60 s) logistic</text>
<rect x="990" y="60" width="120" height="50" rx="8"/><text x="1050" y="82">alert</text><text x="1050" y="99" class="sm">cross-view</text>
<path d="M160,78L206,35M160,92L206,135M375,35H416M375,135H416M595,35H646M595,135H646M760,35L806,72M760,135L806,98M960,85H986" class="ed" marker-end="url(#ar)"/>
</svg>'''


PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cross-view intrusion detection: fusing an L3/4 and an L7 graph attention network</title>
<style>
:root{color-scheme:light;--bg:#f7f7f5;--s1:#ffffff;--s2:#f0f0ee;--t1:#191919;--t2:#666666;--bd:#e3e3e0;--grid:#ececea;
--B:#257de0;--B2:#f47230;--C:#00b894;--mlp:#999999;--norm:#999999;--atk:#e76f51;--acc:#00b894}
:root[data-theme=dark]{color-scheme:dark;--bg:#111111;--s1:#191919;--s2:#222222;--t1:#efefef;--t2:#9c9c9c;--bd:#2e2e2e;--grid:#2a2a2a;
--B:#338ced;--B2:#e76624;--C:#1bc9a4;--mlp:#8a8a8a;--norm:#8a8a8a;--atk:#eb6263;--acc:#1bc9a4}
*{box-sizing:border-box}body{margin:0;font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--t1)}
header{padding:32px 32px 8px;max-width:1280px;margin:auto}h1{font-size:25px;margin:0 0 4px;text-wrap:balance}.sub{color:var(--t2);margin:0 0 18px;max-width:960px}
nav{position:sticky;top:0;z-index:5;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(8px);border-bottom:1px solid var(--bd)}
nav .in{max-width:1280px;margin:auto;padding:8px 32px;display:flex;gap:4px;flex-wrap:wrap;align-items:center}
nav a{color:var(--t2);text-decoration:none;padding:5px 10px;border-radius:6px;font-size:14px}nav a:hover{background:var(--s2);color:var(--t1)}
nav .sp{flex:1}button.tg{background:var(--s1);color:var(--t1);border:1px solid var(--bd);border-radius:6px;padding:5px 10px;cursor:pointer;font:inherit;font-size:13px}
main{max-width:1280px;margin:auto;padding:0 32px 64px}section{padding-top:28px;scroll-margin-top:50px}
h2{font-size:21px;margin:12px 0 6px;display:flex;align-items:center;gap:10px}h2 .n{display:inline-grid;place-items:center;width:28px;height:28px;border-radius:50%;background:var(--acc);color:#fff;font-size:14px}
h3{font-size:15px;margin:0 0 10px;display:flex;align-items:center;gap:10px;flex-wrap:wrap}.lead{color:var(--t2);max-width:960px;margin:0 0 14px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.kpi{background:var(--s1);border:1px solid var(--bd);border-radius:10px;padding:14px 16px}.kl{color:var(--t2);font-size:13px}.kv{font-size:26px;font-weight:600;font-variant-numeric:tabular-nums}.ks{color:var(--t2);font-size:12.5px}
.card{background:var(--s1);border:1px solid var(--bd);border-radius:10px;padding:16px;margin:12px 0;min-width:0}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}.grid2 .card{margin:0}.grid2{margin:12px 0}@media(max-width:900px){.grid2{grid-template-columns:1fr}}
.chart{height:340px;width:100%}.chart.tall{height:460px}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{padding:6px 8px;border-bottom:1px solid var(--bd);text-align:left}th{color:var(--t2);font-weight:500}
td.num{text-align:right;font-variant-numeric:tabular-nums}.sw{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:7px}
.sB{background:var(--B)}.sB2{background:var(--B2)}.sC{background:var(--C)}.foot{color:var(--t2);font-size:12.5px;margin:8px 0 0}
.seg{display:inline-flex;border:1px solid var(--bd);border-radius:7px;overflow:hidden}.seg button{background:transparent;border:0;color:var(--t2);padding:3px 10px;cursor:pointer;font:inherit;font-size:12.5px}
.seg button.on{background:var(--s2);color:var(--t1)}
details.notes{background:var(--s2);border-radius:8px;padding:8px 14px;margin:12px 0}details.notes summary{cursor:pointer;color:var(--t2);font-size:13.5px}details.notes li{margin:4px 0}
.pipe{width:100%;height:auto;background:var(--s1);border:1px solid var(--bd);border-radius:10px;padding:10px}
.pipe rect{fill:var(--s2);stroke:var(--bd)}.pipe rect.mB{stroke:var(--B);stroke-width:2}.pipe rect.mB2{stroke:var(--B2);stroke-width:2}.pipe rect.mC{stroke:var(--C);stroke-width:2}
.pipe text{fill:var(--t1);font-size:13px;text-anchor:middle}.pipe text.sm{fill:var(--t2);font-size:11px}
.pipe .ed{fill:none;stroke:var(--t2);stroke-width:1.5}.pipe .ah{fill:var(--t2)}
.gal{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:12px}figure{margin:0;background:var(--s1);border:1px solid var(--bd);border-radius:8px;padding:8px}
figure img{width:100%;background:#fff;border-radius:4px}figcaption{font-size:11.5px;color:var(--t2);word-break:break-all;margin-top:4px}
code{font-size:12.5px}@media print{nav,.seg,button{display:none}details.notes{display:none}section{break-inside:avoid}}
</style><script>/*PLOTLY*/</script></head><body>
<header><h1>Cross-view intrusion detection: fusing an L3/4 and an L7 graph attention network</h1>
<p class="sub">The main detector late-fuses two independent single-view GATs — a packet-level L3/4 host network and an
application-level L7 payload network (trained on CSIC-2010) — at the (client-IP, 60&nbsp;s window) level, and is
compared against each view on its own. Generated <!--GEN--> from the pipeline outputs.</p><div class="kpis"><!--KPI--></div></header>
<nav><div class="in"><a href="#s1">1 Setup</a><a href="#s2">2 Method</a><a href="#s3">3 Results</a><a href="#s4">4 Per family</a>
<a href="#s5">5 Stability</a><a href="#s6">6 Conclusions</a><a href="#s7">Appendix</a><span class="sp"></span><button class="tg" id="theme">Toggle dark</button></div></nav>
<main><!--SECTIONS--></main>
<script>
const D=/*DATA*/;
const FV=D.fusion?D.fusion.views:[];
const FCOL={l34:'--B',l7:'--B2',fused:'--C'};
const state={cm:'fused',hist:'fused'};
const css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const col=k=>css(FCOL[k]);
function base(extra={}){const t=css('--t1'),t2=css('--t2'),g=css('--grid');
 return Object.assign({paper_bgcolor:'rgba(0,0,0,0)',plot_bgcolor:'rgba(0,0,0,0)',font:{family:'system-ui,sans-serif',size:12,color:t},
  margin:{l:56,r:16,t:12,b:44},legend:{orientation:'h',y:1.14,x:0,font:{size:11}},hoverlabel:{font:{size:12}},
  xaxis:{gridcolor:g,zerolinecolor:g,linecolor:t2,tickcolor:t2,automargin:true},yaxis:{gridcolor:g,zerolinecolor:g,linecolor:t2,tickcolor:t2,automargin:true},bargap:.25,bargroupgap:.1},extra)}
const CFG={displaylogo:false,responsive:true,displayModeBar:false};
const P=(id,data,lay)=>{const el=document.getElementById(id);if(el)Plotly.react(el,data,base(lay),CFG)};
const f3=x=>x==null?'–':Number(x).toFixed(3);

function fam(){if(!D.fusion||!D.fusion.per_class.length)return;const pc=[...D.fusion.per_class].sort((a,b)=>a.n-b.n);
 P('c_fam',[{type:'bar',orientation:'h',y:pc.map(r=>r.attack_class),x:pc.map(r=>r.n),marker:{color:css('--acc')},
  hovertemplate:'%{y}: %{x} attack buckets<extra></extra>'}],{xaxis:{title:'attack buckets'},margin:{l:120,r:12,t:8,b:40}})}
function fbars(){if(!D.fusion)return;const F=D.fusion,M=[['f1','F1'],['precision','Precision'],['recall','Recall'],['roc_auc','ROC-AUC'],['pr_auc','PR-AUC'],['fpr','FPR↓']];
 P('c_fbars',F.views.map(v=>({type:'bar',name:v.name,x:M.map(m=>m[1]),y:M.map(m=>F.res[v.key].m[m[0]]??0),marker:{color:col(v.key)},
  texttemplate:'%{y:.2f}',textposition:'outside',textfont:{size:9,color:css('--t2')},cliponaxis:false,hovertemplate:v.name+'<br>%{x}: %{y:.3f}<extra></extra>'})),
  {barmode:'group',yaxis:{range:[0,1.12],title:'score'},legend:{orientation:'h',y:-0.18,font:{size:10}},margin:{l:48,r:12,t:10,b:76}})}
function froc(){if(!D.fusion)return;const F=D.fusion,tr=F.views.flatMap(v=>{const r=F.res[v.key];return [
  {type:'scatter',mode:'lines',name:`${v.name} (AUC ${f3(r.m.roc_auc)})`,x:r.roc.x,y:r.roc.y,line:{color:col(v.key),width:2},legendgroup:v.key,hovertemplate:'FPR %{x:.3f}<br>TPR %{y:.3f}<extra>'+v.name+'</extra>'},
  {type:'scatter',mode:'markers',x:[r.op.fpr],y:[r.op.tpr],marker:{size:9,color:col(v.key),line:{color:css('--s1'),width:2}},legendgroup:v.key,showlegend:false,hoverinfo:'skip'}]});
 tr.push({type:'scatter',mode:'lines',x:[0,1],y:[0,1],line:{dash:'dash',color:css('--t2'),width:1},showlegend:false,hoverinfo:'skip'});
 P('c_froc',tr,{xaxis:{range:[0,1.01],title:'false positive rate'},yaxis:{range:[0,1.02],title:'true positive rate'},legend:{orientation:'h',y:1.16,font:{size:10}},margin:{l:52,r:12,t:34,b:44}})}
function fcm(){if(!D.fusion)return;const k=state.cm,c=D.fusion.res[k].cm,z=c.map(r=>{const t=r[0]+r[1]||1;return r.map(v=>v/t)});
 P('c_fcm',[{type:'heatmap',z,x:['predicted normal','predicted attack'],y:['true normal','true attack'],zmin:0,zmax:1,colorscale:[[0,css('--s2')],[1,col(k)]],showscale:false,
  text:z.map((r,a)=>r.map((v,b)=>`${v.toFixed(3)}<br>(${c[a][b].toLocaleString()})`)),texttemplate:'%{text}',textfont:{size:14},hovertemplate:'%{y} → %{x}: %{z:.3f}<extra></extra>'}],
  {yaxis:{autorange:'reversed'},margin:{l:96,r:10,t:10,b:40}})}
function fhist(){if(!D.fusion)return;const k=state.hist,h=D.fusion.res[k].hist,e=h.edges,mid=e.slice(0,-1).map((x,i)=>(x+e[i+1])/2);
 P('c_fhist',[{type:'bar',x:mid,y:h.normal,name:'normal buckets',marker:{color:css('--norm')},opacity:.7,hovertemplate:'p %{x:.2f}: %{y}<extra>normal</extra>'},
  {type:'bar',x:mid,y:h.attack,name:'attack buckets',marker:{color:css('--atk')},opacity:.75,hovertemplate:'p %{x:.2f}: %{y}<extra>attack</extra>'}],
  {barmode:'overlay',bargap:0,xaxis:{range:[0,1],title:'score ('+FV.find(v=>v.key===k).name+')'},yaxis:{type:'log',title:'buckets (log)'},legend:{orientation:'h',y:1.14,font:{size:10}},margin:{l:52,r:12,t:28,b:44}})}
function fcls(){if(!D.fusion||!D.fusion.per_class.length)return;const pc=D.fusion.per_class,labs=pc.map(r=>`${r.attack_class} (n=${r.n})`);
 P('c_fcls',[{type:'bar',orientation:'h',name:'fused detected',y:labs,x:pc.map(r=>r.detected),marker:{color:css('--C')},texttemplate:'%{x:.2f}',textposition:'outside',textfont:{size:9,color:css('--t2')},cliponaxis:false,hovertemplate:'%{y}<br>fused %{x:.2f}<extra></extra>'},
  {type:'bar',orientation:'h',name:'L3/4 coverage',y:labs,x:pc.map(r=>r.l34_cov),marker:{color:css('--B')},opacity:.5,hovertemplate:'%{y}<br>L3/4 cov %{x:.2f}<extra></extra>'},
  {type:'bar',orientation:'h',name:'L7 coverage',y:labs,x:pc.map(r=>r.l7_cov),marker:{color:css('--B2')},opacity:.5,hovertemplate:'%{y}<br>L7 cov %{x:.2f}<extra></extra>'}],
  {barmode:'group',xaxis:{range:[0,1.14],title:'rate'},yaxis:{autorange:'reversed'},legend:{orientation:'h',y:-0.08,font:{size:10}},margin:{l:150,r:12,t:10,b:60}})}
function seedbars(){const rows=[['L3/4 (cluster)','l34','--B'],['L7 (CSIC)','l7','--B2']].filter(r=>D.train[r[1]]);if(!rows.length)return;
 P('c_seed',['f1','auc'].map(mt=>({type:'bar',name:mt==='f1'?'test F1':'test ROC-AUC',x:rows.map(r=>r[0]),y:rows.map(r=>D.train[r[1]][mt+'_mean']),
  error_y:{type:'data',array:rows.map(r=>D.train[r[1]][mt+'_std']),color:css('--t2'),thickness:1.2},marker:{color:mt==='f1'?css('--B'):css('--t2')},
  hovertemplate:'%{x}: %{y:.4f}<extra>'+(mt==='f1'?'F1':'AUC')+'</extra>'})),{barmode:'group',yaxis:{range:[0,1.05],title:'mean ± sd over seeds'},margin:{l:52,r:10,t:30,b:30}})}

function segs(){document.querySelectorAll('.seg').forEach(el=>{const t=el.dataset.target;el.innerHTML='';FV.forEach(v=>{
 const b=document.createElement('button');b.textContent=v.name.split(/[ :]/)[0];b.title=v.name;b.className=state[t]===v.key?'on':'';
 b.onclick=()=>{state[t]=v.key;segs();({cm:fcm,hist:fhist})[t]()};el.appendChild(b)})})}
function all(){fam();fbars();froc();fcm();fhist();fcls();seedbars()}
const root=document.documentElement,saved=localStorage.getItem('thesis-theme');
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

"""
Build the offline cross-view fusion dashboard: ai-model/dashboard/index_fusion.html

Compares the two STANDALONE single-view detectors against the decoupled CROSS-VIEW late fusion:

  L3/4 only   standalone L3/4 host GAT          model_l34.pt   (two_view_hetero_gat.py --views l34)
  L7 only     standalone L7 payload GAT, CSIC   model_l7.pt    (l7/l7_payload_gat.py, cross-domain)
  cross-view  logistic-stack late fusion        (L3/4 (+) L7)  (l7/fuse.py)

Reads ONLY existing outputs (never retrains), all produced by l7/fuse.py + l7/ab_compare_abc.py:
  ab_results/fusion_buckets.csv    per (client,window) bucket: y, attack_class, p/alert per view + fused
  ab_results/fusion_metrics.csv    the metric table
  ab_results/fusion_by_class.csv   per-attack-class detection + L3/4 / L7 coverage
  ab_results/fusion.png, abc_auc.png   appendix figures

Charts are Plotly with plotly.js INLINED, so the file works offline (defense room).
  .venv/bin/python dashboard/build_dashboard_fusion.py        # -> dashboard/index_fusion.html
"""
import base64, datetime, glob, json, os, sys
import numpy as np
import pandas as pd
from sklearn.metrics import (average_precision_score, confusion_matrix, precision_recall_curve,
                             roc_auc_score, roc_curve)
from plotly.offline import get_plotlyjs

HERE = os.path.dirname(os.path.abspath(__file__))
AI = os.path.dirname(HERE)
AB = os.path.join(AI, 'ab_results')

VIEWS = [('l34', 'L3/4 only (standalone)', 'B'),
         ('l7', 'L7 only — CSIC, cross-domain (standalone)', 'B2'),
         ('fused', 'Cross-view: L3/4 ⊕ L7 (late-fusion stack)', 'C')]
COLS = {'l34': ('p_l34_max', 'alert_l34'), 'l7': ('p_l7_max', 'alert_l7'),
        'fused': ('p_fused_stack', 'alert_fused_stack')}


def clean(o):
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return clean(o.tolist())
    if isinstance(o, (np.floating, float)):
        return None if (o is None or (isinstance(o, float) and np.isnan(o))) else float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    return o


def _metrics(y, p, alert):
    tn, fp, fn, tp = confusion_matrix(y, alert, labels=[0, 1]).ravel()
    prec = tp / max(tp + fp, 1); rec = tp / max(tp + fn, 1)
    one = len(set(y.tolist())) < 2
    return dict(precision=prec, recall=rec, f1=2 * prec * rec / max(prec + rec, 1e-12),
                fpr=fp / max(fp + tn, 1),
                roc_auc=None if one else roc_auc_score(y, p),
                pr_auc=None if one else average_precision_score(y, p),
                cm=[[int(tn), int(fp)], [int(fn), int(tp)]])


def _view_result(df, p_col, a_col):
    y = df['y'].astype(int).values
    p = df[p_col].astype(float).values
    al = df[a_col].astype(int).values
    m = _metrics(y, p, al)
    fx, fy, _ = roc_curve(y, p)
    py, px, _ = precision_recall_curve(y, p)
    edges = np.linspace(0, 1, 26)
    hn, _ = np.histogram(p[y == 0], bins=edges)
    ha, _ = np.histogram(p[y == 1], bins=edges)
    op = dict(fpr=al[y == 0].mean(), tpr=al[y == 1].mean(),
              prec=(y[al == 1] == 1).mean() if al.any() else 0.0)
    return dict(m=m, roc={'x': fx, 'y': fy}, pr={'x': px, 'y': py}, op=op,
                cm=m['cm'], hist={'edges': edges, 'normal': hn, 'attack': ha})


def b64(path):
    with open(path, 'rb') as f:
        return 'data:image/png;base64,' + base64.b64encode(f.read()).decode()


def collect():
    bpath = os.path.join(AB, 'fusion_buckets.csv')
    if not os.path.exists(bpath):
        sys.exit(f'missing {bpath} — run l7/fuse.py first (it writes fusion_buckets.csv)')
    df = pd.read_csv(bpath)
    res = {k: _view_result(df, *COLS[k]) for k, _, _ in VIEWS}
    per_class = []
    bc = os.path.join(AB, 'fusion_by_class.csv')
    if os.path.exists(bc):
        per_class = pd.read_csv(bc).to_dict('records')
    gal = []
    for name, cap in (('fusion.png', 'Fusion vs single views + per-class detection'),
                      ('abc_auc.png', 'A / B / C and fused summary')):
        p = os.path.join(AB, name)
        if os.path.exists(p):
            gal.append((cap, b64(p)))
    best_single = max(res['l34']['m']['f1'], res['l7']['m']['f1'])
    D = dict(generated=datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
             views=[{'key': k, 'name': n, 'c': c} for k, n, c in VIEWS],
             res=res, per_class=per_class,
             n_buckets=int(len(df)), n_attack=int(df['y'].sum()),
             f1_lift=res['fused']['m']['f1'] - best_single)
    return D, gal


def kpis(D):
    f = D['res']['fused']['m']; l34 = D['res']['l34']['m']; l7 = D['res']['l7']['m']
    def card(label, val, sub):
        return f'<div class="kpi"><div class="kl">{label}</div><div class="kv">{val}</div><div class="ks">{sub}</div></div>'
    return ''.join([
        card('Cross-view F1', f'{f["f1"]:.3f}', f'+{D["f1_lift"]:.3f} over best single view'),
        card('Cross-view ROC-AUC', f'{f["roc_auc"]:.3f}', 'bucket-level'),
        card('Cross-view FPR', f'{f["fpr"]:.3f}', f'L3/4 only {l34["fpr"]:.3f} · L7 only {l7["fpr"]:.3f}'),
        card('Test buckets', f'{D["n_buckets"]:,}', f'{D["n_attack"]} attack (client × 60s window)')])


def gallery(gal):
    if not gal:
        return ''
    figs = ''.join(f'<figure><img src="{src}" loading="lazy"><figcaption>{cap}</figcaption></figure>'
                   for cap, src in gal)
    return f'<section id="s5"><h2><span class="n">5</span> Appendix — static figures</h2><div class="gal">{figs}</div></section>'


def build_html(D, gal):
    return (PAGE.replace('/*PLOTLY*/', get_plotlyjs())
            .replace('/*DATA*/', json.dumps(clean(D), separators=(',', ':')))
            .replace('<!--KPI-->', kpis(D)).replace('<!--GAL-->', gallery(gal))
            .replace('<!--GEN-->', D['generated']))


PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cross-view fusion: L3/4 ⊕ L7 intrusion detection</title>
<style>
:root{color-scheme:light;--bg:#f7f7f5;--s1:#ffffff;--s2:#f0f0ee;--t1:#191919;--t2:#666666;--bd:#e3e3e0;--grid:#ececea;
--B:#257de0;--B2:#f47230;--C:#00b894;--norm:#999999;--atk:#e76f51;--acc:#00b894}
:root[data-theme=dark]{color-scheme:dark;--bg:#111111;--s1:#191919;--s2:#222222;--t1:#efefef;--t2:#9c9c9c;--bd:#2e2e2e;--grid:#2a2a2a;
--B:#338ced;--B2:#e76624;--C:#1bc9a4;--norm:#8a8a8a;--atk:#eb6263;--acc:#1bc9a4}
*{box-sizing:border-box}body{margin:0;font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--t1)}
header{padding:32px 32px 8px;max-width:1280px;margin:auto}h1{font-size:25px;margin:0 0 4px;text-wrap:balance}.sub{color:var(--t2);margin:0 0 18px;max-width:950px}
nav{position:sticky;top:0;z-index:5;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(8px);border-bottom:1px solid var(--bd)}
nav .in{max-width:1280px;margin:auto;padding:8px 32px;display:flex;gap:4px;flex-wrap:wrap;align-items:center}
nav a{color:var(--t2);text-decoration:none;padding:5px 10px;border-radius:6px;font-size:14px}nav a:hover{background:var(--s2);color:var(--t1)}
nav .sp{flex:1}button.tg{background:var(--s1);color:var(--t1);border:1px solid var(--bd);border-radius:6px;padding:5px 10px;cursor:pointer;font:inherit;font-size:13px}
main{max-width:1280px;margin:auto;padding:0 32px 64px}section{padding-top:28px;scroll-margin-top:50px}
h2{font-size:21px;margin:12px 0 6px;display:flex;align-items:center;gap:10px}h2 .n{display:inline-grid;place-items:center;width:28px;height:28px;border-radius:50%;background:var(--acc);color:#fff;font-size:14px}
.lead{color:var(--t2);max-width:950px;margin:0 0 14px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.kpi{background:var(--s1);border:1px solid var(--bd);border-radius:10px;padding:14px 16px}.kl{color:var(--t2);font-size:13px}.kv{font-size:26px;font-weight:600;font-variant-numeric:tabular-nums}.ks{color:var(--t2);font-size:12.5px}
.card{background:var(--s1);border:1px solid var(--bd);border-radius:10px;padding:16px;margin:12px 0;min-width:0}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}.grid2 .card{margin:0}.grid2{margin:12px 0}@media(max-width:900px){.grid2{grid-template-columns:1fr}}
.chart{height:360px;width:100%}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{padding:6px 8px;border-bottom:1px solid var(--bd);text-align:left}th{color:var(--t2);font-weight:500}
td.num{text-align:right;font-variant-numeric:tabular-nums}.sw{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:7px}
.foot{color:var(--t2);font-size:12.5px;margin:8px 0 0}
.seg{display:inline-flex;border:1px solid var(--bd);border-radius:7px;overflow:hidden}.seg button{background:transparent;border:0;color:var(--t2);padding:3px 10px;cursor:pointer;font:inherit;font-size:12.5px}
.seg button.on{background:var(--s2);color:var(--t1)}
details.notes{background:var(--s2);border-radius:8px;padding:8px 14px;margin:12px 0}details.notes summary{cursor:pointer;color:var(--t2);font-size:13.5px}details.notes li{margin:4px 0}
.gal{display:grid;grid-template-columns:repeat(auto-fill,minmax(360px,1fr));gap:12px}figure{margin:0;background:var(--s1);border:1px solid var(--bd);border-radius:8px;padding:8px}
figure img{width:100%;background:#fff;border-radius:4px}figcaption{font-size:11.5px;color:var(--t2);margin-top:4px}
@media print{nav,.seg,button{display:none}section{break-inside:avoid}}
</style><script>/*PLOTLY*/</script></head><body>
<header><h1>Cross-view intrusion detection: two standalone views vs. the fused detector</h1>
<p class="sub">An L3/4 host GAT and an L7 payload GAT (trained on CSIC-2010) scored independently, then
late-fused with a logistic stack at the (client-IP, 60&nbsp;s window) level. The fused detector keeps the
recall of the L3/4 view while cutting its false alarms with the L7 view's precision. Generated <!--GEN-->.</p>
<div class="kpis"><!--KPI--></div></header>
<nav><div class="in"><a href="#s1">1 Metrics</a><a href="#s2">2 ROC &amp; scores</a><a href="#s3">3 Per attack family</a>
<a href="#s4">4 Confusion</a><a href="#s5">Appendix</a><span class="sp"></span><button class="tg" id="theme">Toggle dark</button></div></nav>
<main>
<section id="s1"><h2><span class="n">1</span> Detection metrics — standalone vs cross-view</h2>
<p class="lead">Each bar group is one metric; the three bars are the two standalone views and the fused
cross-view, at each detector's operating threshold (bucket level, test session).</p>
<div class="card"><div id="c_bars" class="chart"></div></div>
<div class="card"><table id="t_metrics"></table><p class="foot">FPR is lower-is-better. AUC/AP are
threshold-free. "lift" = fused F1 minus the better standalone view.</p></div></section>
<section id="s2"><h2><span class="n">2</span> ROC and score separation</h2>
<div class="grid2"><div class="card"><h3 style="margin:0 0 8px">ROC (bucket level)</h3><div id="c_roc" class="chart"></div></div>
<div class="card"><h3 style="margin:0 0 8px;display:flex;gap:8px;align-items:center">Score separation
<span class="seg" data-target="hist"></span></h3><div id="c_hist" class="chart"></div></div></div></section>
<section id="s3"><h2><span class="n">3</span> Per attack family — complementary coverage</h2>
<p class="lead">Fused detection rate per attack family, with how often each window was seen by the L3/4 view
and by the L7 view. Content attacks (injection/fuzzing) carry L7 coverage; volumetric attacks lean on L3/4.</p>
<div class="card"><div id="c_cls" class="chart" style="height:460px"></div></div></section>
<section id="s4"><h2><span class="n">4</span> Confusion matrices</h2>
<div class="card"><div style="display:flex;gap:8px;align-items:center;margin-bottom:8px">View <span class="seg" data-target="cm"></span></div>
<div id="c_cm" class="chart" style="height:320px"></div></div></section>
<!--GAL-->
</main>
<script>
const D=/*DATA*/;
const VIEWS=D.views;
const state={hist:'l34',cm:'fused'};
const css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const col=k=>css('--'+(VIEWS.find(v=>v.key===k).c));
function base(extra={}){const t=css('--t1'),t2=css('--t2'),g=css('--grid');
 return Object.assign({paper_bgcolor:'rgba(0,0,0,0)',plot_bgcolor:'rgba(0,0,0,0)',font:{family:'system-ui,sans-serif',size:12,color:t},
  margin:{l:56,r:16,t:12,b:44},legend:{orientation:'h',y:1.14,x:0,font:{size:11.5}},hoverlabel:{font:{size:12}},
  xaxis:{gridcolor:g,zerolinecolor:g,linecolor:t2,tickcolor:t2,automargin:true},yaxis:{gridcolor:g,zerolinecolor:g,linecolor:t2,tickcolor:t2,automargin:true},bargap:.25,bargroupgap:.1},extra)}
const CFG={displaylogo:false,responsive:true,displayModeBar:false};
const P=(id,data,lay)=>{const el=document.getElementById(id);if(el)Plotly.react(el,data,base(lay),CFG)};
const f3=x=>x==null?'–':Number(x).toFixed(3);

function bars(){const mets=[['f1','F1'],['precision','Precision'],['recall','Recall'],['roc_auc','ROC-AUC'],['pr_auc','PR-AUC'],['fpr','FPR (lower=better)']];
 P('c_bars',VIEWS.map(v=>({type:'bar',name:v.name,x:mets.map(m=>m[1]),y:mets.map(m=>D.res[v.key].m[m[0]]??0),
  marker:{color:col(v.key)},texttemplate:'%{y:.2f}',textposition:'outside',textfont:{size:9,color:css('--t2')},cliponaxis:false,
  hovertemplate:v.name+'<br>%{x}: %{y:.3f}<extra></extra>'})),
  {barmode:'group',yaxis:{range:[0,1.12],title:'score'},legend:{orientation:'h',y:-0.16,x:0,font:{size:10.5}},margin:{l:48,r:12,t:10,b:70}})}

function table(){const mets=[['f1','F1'],['precision','precision'],['recall','recall'],['fpr','FPR'],['roc_auc','ROC-AUC'],['pr_auc','PR-AUC']];
 let h='<tr><th>view</th>'+mets.map(m=>`<th style="text-align:right">${m[1]}</th>`).join('')+'</tr>';
 VIEWS.forEach(v=>{h+=`<tr><td><span class="sw" style="background:${col(v.key)}"></span>${v.name}</td>`+
  mets.map(m=>`<td class="num">${f3(D.res[v.key].m[m[0]])}</td>`).join('')+'</tr>'});
 document.getElementById('t_metrics').innerHTML=h}

function roc(){const tr=VIEWS.flatMap(v=>{const r=D.res[v.key];return [
  {type:'scatter',mode:'lines',name:`${v.name} (AUC ${f3(r.m.roc_auc)})`,x:r.roc.x,y:r.roc.y,line:{color:col(v.key),width:2},legendgroup:v.key,
   hovertemplate:'FPR %{x:.3f}<br>TPR %{y:.3f}<extra>'+v.name+'</extra>'},
  {type:'scatter',mode:'markers',x:[r.op.fpr],y:[r.op.tpr],marker:{size:10,color:col(v.key),line:{color:css('--s1'),width:2}},legendgroup:v.key,showlegend:false,
   hovertemplate:'operating point<br>FPR %{x:.3f}, TPR %{y:.3f}<extra>'+v.name+'</extra>'}]});
 tr.push({type:'scatter',mode:'lines',x:[0,1],y:[0,1],line:{dash:'dash',color:css('--t2'),width:1},showlegend:false,hoverinfo:'skip'});
 P('c_roc',tr,{xaxis:{range:[0,1.01],title:'false positive rate'},yaxis:{range:[0,1.02],title:'true positive rate'},legend:{orientation:'h',y:1.16,font:{size:10.5}},margin:{l:56,r:12,t:34,b:44}})}

function hist(){const k=state.hist,h=D.res[k].hist,e=h.edges,mid=e.slice(0,-1).map((x,i)=>(x+e[i+1])/2);
 P('c_hist',[{type:'bar',x:mid,y:h.normal,name:'normal buckets',marker:{color:css('--norm')},opacity:.7,hovertemplate:'p %{x:.2f}: %{y}<extra>normal</extra>'},
  {type:'bar',x:mid,y:h.attack,name:'attack buckets',marker:{color:css('--atk')},opacity:.75,hovertemplate:'p %{x:.2f}: %{y}<extra>attack</extra>'}],
  {barmode:'overlay',bargap:0,xaxis:{range:[0,1],title:'score ('+VIEWS.find(v=>v.key===k).name+')'},yaxis:{type:'log',title:'buckets (log)'},legend:{orientation:'h',y:1.14,font:{size:10.5}},margin:{l:52,r:12,t:28,b:44}})}

function cls(){const pc=D.per_class;if(!pc.length){document.getElementById('c_cls').innerHTML='<p class="foot">no per-class file</p>';return}
 const labs=pc.map(r=>`${r.attack_class} (n=${r.n})`);
 const tr=[{type:'bar',orientation:'h',name:'fused detected',y:labs,x:pc.map(r=>r.detected),marker:{color:col('fused')},
   texttemplate:'%{x:.2f}',textposition:'outside',textfont:{size:9,color:css('--t2')},cliponaxis:false,hovertemplate:'%{y}<br>fused detected %{x:.2f}<extra></extra>'},
  {type:'bar',orientation:'h',name:'L3/4 coverage',y:labs,x:pc.map(r=>r.l34_cov),marker:{color:col('l34')},opacity:.55,hovertemplate:'%{y}<br>L3/4 cov %{x:.2f}<extra></extra>'},
  {type:'bar',orientation:'h',name:'L7 coverage',y:labs,x:pc.map(r=>r.l7_cov),marker:{color:col('l7')},opacity:.55,hovertemplate:'%{y}<br>L7 cov %{x:.2f}<extra></extra>'}];
 P('c_cls',tr,{barmode:'group',xaxis:{range:[0,1.14],title:'rate'},yaxis:{autorange:'reversed'},legend:{orientation:'h',y:-0.08,font:{size:10.5}},margin:{l:150,r:12,t:10,b:60}})}

function cm(){const k=state.cm,c=D.res[k].cm,z=c.map(r=>{const t=r[0]+r[1]||1;return r.map(v=>v/t)});
 P('c_cm',[{type:'heatmap',z,x:['predicted normal','predicted attack'],y:['true normal','true attack'],zmin:0,zmax:1,colorscale:[[0,css('--s2')],[1,col(k)]],showscale:false,
  text:z.map((r,a)=>r.map((v,b)=>`${v.toFixed(3)}<br>(${c[a][b].toLocaleString()})`)),texttemplate:'%{text}',textfont:{size:14},
  hovertemplate:'%{y} → %{x}: %{z:.3f}<extra></extra>'}],{yaxis:{autorange:'reversed'},margin:{l:96,r:10,t:10,b:40}})}

function segs(){document.querySelectorAll('.seg').forEach(el=>{const t=el.dataset.target;el.innerHTML='';VIEWS.forEach(v=>{
 const b=document.createElement('button');b.textContent=v.name.split(' ')[0];b.title=v.name;b.className=state[t]===v.key?'on':'';
 b.onclick=()=>{state[t]=v.key;segs();({hist,cm})[t]()};el.appendChild(b)})})}
function all(){bars();table();roc();hist();cls();cm()}
const root=document.documentElement,saved=localStorage.getItem('thesis-theme');
root.dataset.theme=saved||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light');
document.getElementById('theme').onclick=()=>{root.dataset.theme=root.dataset.theme==='dark'?'light':'dark';localStorage.setItem('thesis-theme',root.dataset.theme);all()};
segs();all();
</script></body></html>'''


def main():
    D, gal = collect()
    out = os.path.join(HERE, 'index_fusion.html')
    with open(out, 'w') as f:
        f.write(build_html(D, gal))
    print(f'wrote {out} ({os.path.getsize(out) / 1e6:.1f} MB)')


if __name__ == '__main__':
    main()

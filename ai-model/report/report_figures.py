"""
Figures + numbers for the phase-2 report (BCDK2_C44), CROSS-VIEW edition.

The report's main method is the decoupled cross-view detector: a standalone L3/4 host GAT (UNSW-NB15) and a
standalone L7 payload GAT (CSIC-2010), late-fused at the (client-IP, 60 s window) level. These figures compare
the fused detector against each standalone view and show complementary per-family coverage.

Reads ONLY existing pipeline outputs (same inputs as dashboard/build_dashboard.py):
  ab_results/fusion_buckets.csv, fusion_by_class.csv      bucket-level scores + per-family coverage
  ab_results/logs/train_{l7,cluster_l34}.log              single-view in-domain seed stability
  l7/data/*/requests_l7.csv, unsw/data/*/netflows.csv     class makeup
  model_l34.pt, model_l7.pt                                thresholds / val scores
Writes
  report/figs/fig*.png      200 dpi, ~16 cm wide, Vietnamese labels, Times-compatible serif
  report/figs/numbers.json  every number the report text quotes

  .venv/bin/python report/report_figures.py
"""
import json, os, sys
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Circle
from matplotlib.colors import LinearSegmentedColormap

HERE = os.path.dirname(os.path.abspath(__file__))
AI = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(AI, 'dashboard')); sys.path.insert(0, AI); sys.path.insert(0, os.path.join(AI, 'l7'))
import build_dashboard as bd     # noqa: E402  (fusion_data, label_counts, parse_seedlog, clean, tv, lp)

OUT = os.path.join(HERE, 'figs')
AB = os.path.join(AI, 'ab_results')
C_L34, C_L7, C_FUSE, C_NORM, C_ATK, INK, INK2 = '#257de0', '#f47230', '#00b894', '#999999', '#e76f51', '#191919', '#666666'
VCOL = {'l34': C_L34, 'l7': C_L7, 'fused': C_FUSE}
VNAME = {'l34': 'L3/4 độc lập', 'l7': 'L7 độc lập (CSIC)', 'fused': 'Hợp nhất (cross-view)'}
W_IN = 16 / 2.54

plt.rcParams.update({'font.family': 'Liberation Serif', 'font.size': 10.5, 'axes.edgecolor': INK2, 'axes.labelcolor': INK,
                     'xtick.color': INK2, 'ytick.color': INK2, 'axes.grid': True, 'grid.color': '#e6e6e6', 'grid.linewidth': .6,
                     'axes.axisbelow': True, 'axes.spines.top': False, 'axes.spines.right': False, 'legend.frameon': False,
                     'savefig.dpi': 200, 'savefig.bbox': 'tight', 'savefig.pad_inches': .05})


def save(fig, name):
    fig.savefig(os.path.join(OUT, name)); plt.close(fig); print('  wrote', name)


def box(ax, x, y, w, h, title, sub='', edge=INK2, lw=1.0, fill='#f3f3f1', fs=9.5):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle='round,pad=0,rounding_size=0.12', fc=fill, ec=edge, lw=lw))
    ax.text(x + w / 2, y + h * (0.64 if sub else 0.5), title, ha='center', va='center', fontsize=fs, color=INK)
    if sub:
        ax.text(x + w / 2, y + h * 0.3, sub, ha='center', va='center', fontsize=fs - 1.5, color=INK2)


def arrow(ax, x0, y0, x1, y1, rad=0.0, col=INK2):
    ax.annotate('', (x1, y1), (x0, y0), arrowprops=dict(arrowstyle='-|>', color=col, lw=1.1, shrinkA=0, shrinkB=0,
                                                        connectionstyle=f'arc3,rad={rad}'))


def canvas(w, h):
    fig, ax = plt.subplots(figsize=(W_IN, W_IN * h / w))
    ax.set_xlim(0, w); ax.set_ylim(0, h); ax.set_aspect('equal'); ax.axis('off')
    return fig, ax


# ----------------------------------------------------------------------------- diagrams
def fig_pipeline():
    """Decoupled cross-view: two independent views -> two GATs -> late fusion -> alert."""
    fig, ax = canvas(10, 3.6)
    box(ax, 0.1, 2.55, 2.2, .85, 'UNSW-NB15', 'flow L3/4 (Argus)')
    box(ax, 0.1, 0.2, 2.2, .85, 'CSIC-2010', 'HTTP request L7')
    box(ax, 2.95, 2.55, 2.3, .85, 'GAT L3/4', 'đồ thị flow–host', edge=C_L34, lw=1.6)
    box(ax, 2.95, 0.2, 2.3, .85, 'GAT L7', 'đồ thị token request', edge=C_L7, lw=1.6)
    box(ax, 5.9, 2.55, 1.5, .85, 'p_l34', 'mỗi flow')
    box(ax, 5.9, 0.2, 1.5, .85, 'p_l7', 'mỗi request')
    box(ax, 7.75, 1.38, 2.15, .85, 'Hợp nhất muộn', '(client, 60 s)', edge=C_FUSE, lw=1.8)
    box(ax, 7.95, 0.2, 1.75, .62, 'Cảnh báo', fs=9)
    for y in (2.975, 0.625):
        arrow(ax, 2.3, y, 2.95, y); arrow(ax, 5.25, y, 5.9, y)
    arrow(ax, 7.4, 2.975, 7.75, 1.95, rad=-.25, col=C_FUSE)
    arrow(ax, 7.4, 0.625, 7.75, 1.65, rad=.25, col=C_FUSE)
    arrow(ax, 8.825, 1.38, 8.825, 0.82, col=C_FUSE)
    ax.text(5.0, 3.52, 'Hai góc nhìn độc lập — không dùng chung dữ liệu huấn luyện', ha='center', fontsize=8.5, color=INK2)
    save(fig, 'fig2_1_pipeline.png')


def fig_arch_l34():
    fig, ax = canvas(10, 4.4)
    hosts = [(0.55, 3.1), (1.6, 3.1), (2.65, 3.1)]
    flows = [(0.25, 1.15), (0.85, 1.15), (1.45, 1.15), (2.05, 1.15), (2.65, 1.15)]
    for f, hh in [(0, 0), (0, 1), (1, 1), (1, 2), (2, 2), (3, 1), (3, 2), (4, 0), (4, 2)]:
        ax.plot([flows[f][0], hosts[hh][0]], [flows[f][1] + .16, hosts[hh][1] - .2], color='#bdbdbd', lw=1, zorder=1)
    for x, y in hosts:
        ax.add_patch(Circle((x, y), .2, fc='#ffffff', ec=INK2, lw=1.2, zorder=2))
    for i, (x, y) in enumerate(flows):
        ax.add_patch(FancyBboxPatch((x - .16, y - .16), .32, .32, boxstyle='round,pad=0,rounding_size=0.05',
                                    fc=C_ATK if i == 3 else C_NORM, ec='none', zorder=2))
    ax.text(1.6, 3.55, 'host (địa chỉ IP nguồn/đích)', ha='center', fontsize=8.5, color=INK2)
    ax.text(1.45, .62, 'flow: 20 đặc trưng Argus + proto/state', ha='center', fontsize=8.5, color=INK2)
    ax.text(1.45, .25, 'mỗi flow nối với host nguồn và host đích', ha='center', fontsize=8.5, color=INK2)
    ax.text(1.6, 4.05, '(a) Đồ thị hai phía flow–host', ha='center', fontsize=9.5, color=INK)
    arrow(ax, 3.15, 2.15, 3.85, 2.15)
    x0, w, h = 3.95, 2.55, .85
    ax.text(x0 + w / 2 + 1.55, 4.05, '(b) Mạng GAT L3/4', ha='center', fontsize=9.5, color=INK)
    box(ax, x0, 2.95, w, h, 'Chiếu đặc trưng', 'Linear → 128 chiều')
    box(ax, x0, 1.72, w, h, 'GATv2 vòng 1', 'flow → host → flow')
    box(ax, x0, .49, w, h, 'GATv2 vòng 2', 'flow → host → flow')
    box(ax, 7.3, 1.72, w, h, 'Bộ phân loại', 'MLP 2 lớp + softmax', edge=C_L34, lw=1.6)
    box(ax, 7.3, .49, w, h, 'Cảnh báo', 'p_l34 ≥ τ')
    arrow(ax, x0 + w / 2, 2.95, x0 + w / 2, 1.72 + h); arrow(ax, x0 + w / 2, 1.72, x0 + w / 2, .49 + h)
    arrow(ax, x0 + w, .49 + h / 2, 7.3, 1.72 + h / 2, rad=.3); arrow(ax, 7.3 + w / 2, 1.72, 7.3 + w / 2, .49 + h)
    save(fig, 'fig3_1_arch_l34.png')


def fig_arch_l7():
    """The HTTP request line as a token graph with a <REQ> readout hub -> GATv2 -> p_l7."""
    fig, ax = canvas(10, 4.0)
    ax.text(2.4, 3.9, '(a) Đồ thị token của một HTTP request', ha='center', fontsize=9.5, color=INK)
    toks = [('GET', 1.05), ('/login', 1.95), ('uid', 2.85), ("1' OR 1=1", 3.95)]
    ty = 2.3
    for i, (txt, x) in enumerate(toks):
        fc = C_ATK if i == 3 else '#eef2f7'
        box(ax, x - .62, ty, 1.24, .55, txt, fs=8.5, fill=fc, edge=INK2)
        if i:
            ax.plot([toks[i - 1][1] + .62, x - .62], [ty + .27, ty + .27], color='#bdbdbd', lw=1, zorder=1)
    ax.text(1.05, ty - .25, 'method', ha='center', fontsize=7.5, color=INK2)
    ax.text(1.95, ty - .25, 'path', ha='center', fontsize=7.5, color=INK2)
    ax.text(3.4, ty - .25, 'query khóa=giá trị', ha='center', fontsize=7.5, color=INK2)
    ax.add_patch(Circle((2.4, .95), .42, fc='#ffffff', ec=C_L7, lw=1.8, zorder=3))
    ax.text(2.4, .95, '<REQ>', ha='center', va='center', fontsize=8.5, color=INK)
    for txt, x in toks:
        ax.plot([x, 2.4], [ty, 1.3], color='#d8b79c', lw=.8, ls=(0, (3, 2)), zorder=1)
    ax.text(2.4, .32, 'nút đọc tổng hợp cả request', ha='center', fontsize=7.5, color=INK2)
    arrow(ax, 4.75, 2.0, 5.35, 2.0)
    ax.text(7.5, 3.9, '(b) Mạng GAT L7', ha='center', fontsize=9.5, color=INK)
    x0, w, h = 5.5, 2.5, .72
    box(ax, x0, 2.78, w, h, 'Đặc trưng nút', 'loại token + thống kê ký tự + hashing')
    box(ax, x0, 1.72, w, h, 'GATv2 ×2', 'truyền tin trên đồ thị token', edge=C_L7, lw=1.6)
    box(ax, x0, .66, w, h, 'Đọc nút <REQ>', 'MLP + softmax → p_l7')
    arrow(ax, x0 + w / 2, 2.78, x0 + w / 2, 1.72 + h); arrow(ax, x0 + w / 2, 1.72, x0 + w / 2, .66 + h)
    ax.text(x0 + w / 2, .3, 'hashing-trick: từ vựng cố định,\nan toàn với token lạ khi chuyển miền', ha='center', va='center', fontsize=7.5, color=INK2)
    save(fig, 'fig3_2_arch_l7.png')


def fig_fusion():
    """Late-fusion: bucket the two views at (client, 60 s), stack six scores, one threshold."""
    fig, ax = canvas(10, 3.0)
    box(ax, 0.1, 2.0, 2.4, .8, 'p_l34 mỗi flow', 'saddr, stime', edge=C_L34)
    box(ax, 0.1, 0.2, 2.4, .8, 'p_l7 mỗi request', 'caller_ip, ts', edge=C_L7)
    box(ax, 3.1, 1.1, 2.6, .9, 'Gộp theo bucket', '(client, cửa sổ 60 s)\nmax và mean mỗi view')
    box(ax, 6.2, 1.1, 2.0, .9, 'Bộ xếp chồng', 'hồi quy logistic\n6 đặc trưng', edge=C_FUSE, lw=1.8)
    box(ax, 8.6, 1.15, 1.3, .8, 'Cảnh báo', 'ngưỡng trên val', fs=8.5)
    arrow(ax, 2.5, 2.4, 3.1, 1.75, rad=-.2); arrow(ax, 2.5, 0.6, 3.1, 1.35, rad=.2)
    arrow(ax, 5.7, 1.55, 6.2, 1.55, col=C_FUSE); arrow(ax, 8.2, 1.55, 8.6, 1.55, col=C_FUSE)
    ax.text(5.0, 0.35, 'đặc trưng: [p_l34 max, p_l34 mean, p_l7 max, p_l7 mean, có_l34, có_l7]',
            ha='center', fontsize=8, color=INK2)
    save(fig, 'fig3_3_fusion.png')


# ----------------------------------------------------------------------------- data
def fig_makeup(unsw, csic):
    fig, (a, b) = plt.subplots(1, 2, figsize=(W_IN, 3.4), gridspec_kw={'width_ratios': [1.7, 1]})
    splits = [('train', 'Train', C_L34), ('val', 'Validation', C_L7), ('test', 'Test', C_FUSE)]
    fams = sorted({k for s in unsw.values() for k in s if k != 'normal'}, key=lambda k: -unsw['train'].get(k, 0))
    labs = ['normal'] + fams; y = np.arange(len(labs)); h = .26
    for j, (s, n, c) in enumerate(splits):
        a.barh(y + (j - 1) * h, [unsw[s].get(l, 0) for l in labs], h, color=c, label=n)
    a.set_xscale('log'); a.set_yticks(y, labs); a.invert_yaxis(); a.grid(axis='y', visible=False)
    a.set_xlabel('số flow (thang log)'); a.set_title('(a) UNSW-NB15 — góc nhìn L3/4', fontsize=10)
    x = np.arange(3); bw = .6
    vals_n = [csic[s]['normal'] for s, *_ in splits]; vals_a = [csic[s]['attack'] for s, *_ in splits]
    b.bar(x, vals_n, bw, color=C_NORM, label='normal'); b.bar(x, vals_a, bw, bottom=vals_n, color=C_ATK, label='anomalous')
    b.set_yscale('log'); b.set_xticks(x, ['Train', 'Val', 'Test']); b.grid(axis='x', visible=False)
    b.set_ylabel('số request (thang log)'); b.set_title('(b) CSIC-2010 — góc nhìn L7', fontsize=10)
    a.legend(ncol=3, loc='lower center', bbox_to_anchor=(.5, 1.06), fontsize=8.5)
    b.legend(ncol=2, loc='lower center', bbox_to_anchor=(.5, 1.06), fontsize=8.5)
    fig.tight_layout(w_pad=2)
    save(fig, 'fig2_2_class_makeup.png')


# ----------------------------------------------------------------------------- results
def fig_metrics(F):
    mets = [('f1', 'F1'), ('precision', 'Precision'), ('recall', 'Recall'), ('roc_auc', 'ROC-AUC'),
            ('pr_auc', 'PR-AUC'), ('fpr', 'FPR↓')]
    fig, ax = plt.subplots(figsize=(W_IN, 3.1))
    x = np.arange(len(mets)); bw = .26
    for j, v in enumerate(('l34', 'l7', 'fused')):
        vals = [F['res'][v]['m'][k] or 0 for k, _ in mets]
        bars = ax.bar(x + (j - 1) * bw, vals, bw, color=VCOL[v], label=VNAME[v])
        for rect, vv in zip(bars, vals):
            ax.text(rect.get_x() + rect.get_width() / 2, vv + .01, f'{vv:.2f}'.replace('.', ','),
                    ha='center', va='bottom', fontsize=6.6, color=INK2)
    ax.set_xticks(x, [m for _, m in mets]); ax.set_ylim(0, 1.12); ax.set_ylabel('giá trị')
    ax.grid(axis='x', visible=False); ax.legend(ncol=3, loc='lower center', bbox_to_anchor=(.5, 1.0), fontsize=9)
    save(fig, 'fig4_1_metrics.png')


def fig_roc(F):
    fig, ax = plt.subplots(figsize=(W_IN, 3.4))
    for v in ('l34', 'l7', 'fused'):
        r = F['res'][v]; au = r['m']['roc_auc']
        ax.plot(r['roc']['x'], r['roc']['y'], color=VCOL[v], lw=1.8,
                label=f'{VNAME[v]} (AUC {au:.3f})'.replace('.', ','))
        ax.plot([r['op']['fpr']], [r['op']['tpr']], 'o', color=VCOL[v], ms=7, mec='white', mew=1.3, zorder=5)
    ax.plot([0, 1], [0, 1], ls='--', color=INK2, lw=.9)
    ax.set_xlim(0, 1.01); ax.set_ylim(0, 1.02); ax.set_xlabel('tỷ lệ dương tính giả (FPR) mức bucket')
    ax.set_ylabel('tỷ lệ phát hiện (TPR) mức bucket')
    ax.legend(loc='lower right', fontsize=9)
    save(fig, 'fig4_2_roc.png')


def fig_cm(F):
    fig, axes = plt.subplots(1, 3, figsize=(W_IN, 2.5))
    for ax, v in zip(axes, ('l34', 'l7', 'fused')):
        cm = np.array(F['res'][v]['cm'], float); z = cm / cm.sum(1, keepdims=True).clip(1)
        ax.imshow(z, cmap=LinearSegmentedColormap.from_list('m', ['#f3f3f1', VCOL[v]]), vmin=0, vmax=1)
        for i in range(2):
            for j in range(2):
                ax.text(j, i, f'{z[i, j]:.2f}\n({int(cm[i, j])})'.replace('.', ','), ha='center', va='center',
                        color='white' if z[i, j] > .5 else INK, fontsize=8.5)
        ax.set_xticks([0, 1], ['dự đoán\nbình thường', 'dự đoán\ntấn công'], fontsize=7.5)
        ax.set_yticks([0, 1], ['thực\nbình thường', 'thực\ntấn công'], fontsize=7.5)
        ax.grid(False); ax.set_title(VNAME[v], fontsize=9.5)
        for s in ax.spines.values():
            s.set_visible(False)
    fig.tight_layout(w_pad=1.5)
    save(fig, 'fig4_3_confusion.png')


def fig_hist(F, th):
    h = F['res']['fused']['hist']; e = np.array(h['edges']); mid = (e[:-1] + e[1:]) / 2; w = e[1] - e[0]
    fig, ax = plt.subplots(figsize=(W_IN, 2.7))
    ax.bar(mid, h['normal'], w, color=C_NORM, alpha=.8, label='bucket bình thường')
    ax.bar(mid, h['attack'], w, color=C_ATK, alpha=.8, label='bucket tấn công')
    ax.axvline(th, color=INK, ls='--', lw=1)
    ax.text(th + .02, max(max(h['normal']), 1) * .6, f'ngưỡng τ = {th:.3f}'.replace('.', ','), fontsize=9, color=INK)
    ax.set_yscale('log'); ax.set_xlim(0, 1); ax.set_xlabel('điểm hợp nhất (cross-view)'); ax.set_ylabel('số bucket (thang log)')
    ax.legend(fontsize=9, loc='upper center')
    save(fig, 'fig4_4_score_hist.png')


def fig_family(F):
    pc = sorted(F['per_class'], key=lambda r: (r['detected'], r['n']))
    labs = [f"{r['attack_class']} (n={r['n']})" for r in pc]
    y = np.arange(len(labs)); h = .26
    fig, ax = plt.subplots(figsize=(W_IN, max(3.2, .42 * len(labs))))
    ax.barh(y + h, [r['detected'] for r in pc], h, color=C_FUSE, label='Hợp nhất phát hiện')
    ax.barh(y, [r['l34_cov'] for r in pc], h, color=C_L34, alpha=.6, label='Độ phủ L3/4')
    ax.barh(y - h, [r['l7_cov'] for r in pc], h, color=C_L7, alpha=.6, label='Độ phủ L7')
    ax.set_yticks(y, labs); ax.invert_yaxis(); ax.set_xlim(0, 1.1); ax.grid(axis='y', visible=False)
    ax.set_xlabel('tỷ lệ')
    ax.legend(ncol=3, loc='lower center', bbox_to_anchor=(.5, 1.0), fontsize=9)
    save(fig, 'fig4_5_per_family.png')


# ----------------------------------------------------------------------------- numbers
def metrics_dict(r):
    return {k: r['m'][k] for k in ('f1', 'precision', 'recall', 'fpr', 'roc_auc', 'pr_auc')}


def main():
    os.makedirs(OUT, exist_ok=True)
    F = bd.fusion_data()
    if F is None:
        sys.exit('ab_results/fusion_buckets.csv not found — run 10_l7_train_and_fuse.sh first')
    unsw = {s: bd.label_counts(os.path.join(AI, 'unsw', 'data', s, 'netflows.csv')) for s in ('train', 'val', 'test')}
    csic = {}
    for s in ('train', 'val', 'test'):
        d = bd.label_counts(os.path.join(AI, 'l7', 'data', s, 'requests_l7.csv'))
        csic[s] = {'normal': d.get('normal', 0), 'attack': d.get('attack', 0)}
    indom = {'l34': bd.parse_seedlog(os.path.join(AB, 'logs', 'train_cluster_l34.log')),
             'l7': bd.parse_seedlog(os.path.join(AB, 'logs', 'train_l7.log'))}
    ck = {}
    c = bd.tv.load_checkpoint(os.path.join(AI, 'model_l34.pt'))
    ck['l34'] = dict(file='model_l34.pt', threshold=c['threshold'], val=c['val_score'], seed=c.get('best_seed'),
                     n_feat=len(c['feat']['num']))
    c = bd.lp.load_checkpoint(os.path.join(AI, 'model_l7.pt'))
    ck['l7'] = dict(file='model_l7.pt', threshold=c['threshold'], val=c['val_score'], seed=c.get('best_seed'),
                    hash=c['hash_buckets'], layers=c['layers'], hid=c['hid'], heads=c['heads'])

    # recover the fused-stack decision boundary from the test buckets (lowest scored "alert")
    bdf = pd.read_csv(os.path.join(AB, 'fusion_buckets.csv'))
    al = bdf.loc[bdf['alert_fused_stack'] == 1, 'p_fused_stack']
    thr_fused = float(al.min()) if len(al) else 0.5

    print('figures')
    fig_pipeline(); fig_arch_l34(); fig_arch_l7(); fig_fusion()
    fig_makeup(unsw, csic)
    fig_metrics(F); fig_roc(F); fig_cm(F); fig_hist(F, thr_fused)
    fig_family(F)

    nums = dict(
        unsw=unsw, csic=csic,
        fusion=dict(metrics={v: metrics_dict(F['res'][v]) for v in ('l34', 'l7', 'fused')},
                    cm={v: F['res'][v]['cm'] for v in ('l34', 'l7', 'fused')},
                    per_class=F['per_class'], n_buckets=F['n_buckets'], n_attack=F['n_attack'], f1_lift=F['f1_lift']),
        indomain=indom, ckpt=ck)
    with open(os.path.join(OUT, 'numbers.json'), 'w') as f:
        json.dump(bd.clean(nums), f, indent=1, ensure_ascii=False)
    print('  wrote numbers.json')


if __name__ == '__main__':
    main()

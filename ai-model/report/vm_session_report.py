"""
Figure + metrics for an external-VM attack session scored by the cluster two-view model (model.pt).

Scores <session>/dataset/netflows.csv with model.pt and renders:
  <session>/vm_detection.png   confusion matrix + per-class detection rate
and prints recall / precision / F1 / FPR.

  .venv/bin/python report/vm_session_report.py <session_dir> [--checkpoint model.pt]
"""
import argparse, os, sys
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap

HERE = os.path.dirname(os.path.abspath(__file__))
AI = os.path.dirname(HERE)
sys.path.insert(0, AI); sys.path.insert(0, os.path.join(AI, 'dashboard'))
import two_view_hetero_gat as tv     # noqa: E402
import build_dashboard as bd         # noqa: E402  (evaluate helper)

C_A, C_NORM, C_ATK, INK, INK2 = '#257de0', '#999999', '#e76f51', '#191919', '#666666'
plt.rcParams.update({'font.family': 'DejaVu Sans', 'font.size': 10.5, 'axes.edgecolor': INK2,
                     'axes.grid': True, 'grid.color': '#e6e6e6', 'axes.axisbelow': True,
                     'axes.spines.top': False, 'axes.spines.right': False, 'savefig.dpi': 200, 'savefig.bbox': 'tight'})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('session')
    ap.add_argument('--checkpoint', default=os.path.join(AI, 'model.pt'))
    ap.add_argument('--device', default='cpu')
    a = ap.parse_args()
    netflows = os.path.join(a.session, 'dataset', 'netflows.csv')
    assert os.path.exists(netflows), f'no netflows at {netflows} (run 04_pcap_to_flows.sh first)'

    ckpt = tv.load_checkpoint(a.checkpoint, device=a.device)
    df = tv.score_netflows(ckpt, netflows, device=a.device)
    assert 'label' in df.columns and df['label'].astype(str).str.lower().ne('normal').any(), \
        'this session has no attack labels; nothing to validate'
    r = bd.evaluate(df); m = r['m']
    print(f"scored {m['n']:,} flows | recall {m['recall']:.3f} | precision {m['precision']:.3f} "
          f"| F1 {m['f1']:.3f} | FPR {m['fpr']:.3f} | ROC-AUC {m['roc_auc']:.3f}")

    fig, (axc, axb) = plt.subplots(1, 2, figsize=(11 / 2.54 * 2, 3.4), gridspec_kw={'width_ratios': [1, 1.3]})
    # confusion matrix (row-normalised)
    cm = np.array(r['cm'], float); z = cm / cm.sum(1, keepdims=True)
    axc.imshow(z, cmap=LinearSegmentedColormap.from_list('m', ['#f3f3f1', C_A]), vmin=0, vmax=1)
    for i in range(2):
        for j in range(2):
            axc.text(j, i, f'{z[i, j]:.3f}\n({int(cm[i, j]):,})', ha='center', va='center',
                     color='white' if z[i, j] > .5 else INK, fontsize=9.5)
    axc.set_xticks([0, 1], ['pred normal', 'pred attack']); axc.set_yticks([0, 1], ['true normal', 'true attack'])
    axc.grid(False); axc.set_title('Confusion (row-normalised)', fontsize=10.5)
    for s in axc.spines.values():
        s.set_visible(False)
    # per-class detection
    pc = r['per_class']
    labs = sorted(pc, key=lambda k: (k != 'normal', k))
    vals = [pc[l]['rate'] for l in labs]
    cols = [C_NORM if l == 'normal' else C_ATK for l in labs]
    y = np.arange(len(labs))
    axb.barh(y, vals, .62, color=cols)
    for yy, v in zip(y, vals):
        axb.text(v + .01, yy, f'{v:.2f}', va='center', fontsize=8.5, color=INK2)
    axb.set_yticks(y, [f"{l} (n={pc[l]['n']:,})" for l in labs]); axb.invert_yaxis()
    axb.set_xlim(0, 1.12); axb.set_xlabel('alert rate (detection for attacks, false alarm for normal)')
    axb.grid(axis='y', visible=False); axb.set_title('Detection by attack type (model.pt)', fontsize=10.5)
    fig.suptitle('External VM attack detected by the cluster two-view GAT', fontsize=12, y=1.03)
    fig.tight_layout(w_pad=2)
    out = os.path.join(a.session, 'vm_detection.png')
    fig.savefig(out); print('wrote', out)


if __name__ == '__main__':
    main()

"""
Method B: an L3/4-only GAT trained on UNSW-NB15.

UNSW-NB15 is a packet-capture dataset. It has per-flow Argus features and real host addresses
but no microservice / L7 information, so this model keeps only the host view of the two-view
model in ../two_view_hetero_gat.py (method A):

  node types : flow, host
  edges      : flow -> host (src & dst role)  ->  host -> flow       (repeated --layers times)
  output     : per-flow attack probability (binary: normal vs attack)

The building blocks (BiGAT layer, threshold tuning, per-class report, explain figures) are imported
unchanged from ../two_view_hetero_gat.py, so A and B differ only in data and in the missing L7 view.

Features
  --features argus  (default)  the 20 Argus counters + proto/state, i.e. EXACTLY the columns the
                               captured cluster netflows.csv has, so this model can be cross-tested
                               on the cluster (and model A on UNSW). Required for ab_compare.py.
  --features full              adds UNSW-only Bro/Argus extras (ct_*, sintpkt, ...). In-domain only.

Usage (from ai-model/, with the venv)
  .venv/bin/python unsw/prepare_unsw.py                                  # once: raw -> unsw/data/*
  .venv/bin/python unsw/unsw_l34_gat.py --seeds 0,1,2,3,4 --save model_unsw.pt \
        --explain unsw/explain/l34
  .venv/bin/python unsw/unsw_l34_gat.py --views none --seeds 0,1,2,3,4    # flow-only MLP baseline
  .venv/bin/python unsw/unsw_l34_gat.py ... --drop_strong                 # drop sttl/dttl
"""
import argparse, math, os, sys
os.environ.setdefault('PYTORCH_CUDA_ALLOC_CONF', 'expandable_segments:True')
import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F
from sklearn.metrics import f1_score, roc_auc_score

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))                       # ai-model/ (method A's module)
from two_view_hetero_gat import (BiGAT, CAP_NUM, CAP_CAT, CAP_STRONG,   # noqa: E402
                                 _best_f1_threshold, _per_class_report, write_explain)

EXTRA_NUM = ['sintpkt', 'dintpkt', 'trans_depth', 'res_bdy_len', 'is_sm_ips_ports', 'ct_state_ttl',
             'ct_flw_http_mthd', 'is_ftp_login', 'ct_ftp_cmd', 'ct_srv_src', 'ct_srv_dst', 'ct_dst_ltm',
             'ct_src_ltm', 'ct_src_dport_ltm', 'ct_dst_sport_ltm', 'ct_dst_src_ltm']
STRONG_FULL = CAP_STRONG | {'ct_state_ttl'}                     # ct_state_ttl is derived from the TTLs
CLASSES = ['Normal', 'Attack']


# ----------------------------------------------------------------------------- data
def read_flows(path, num_cols, max_normal=0, max_per_class=0, seed=0):
    """Read a netflows.csv (UNSW-prepared or captured), clean it, optionally cap class sizes.
    Caps keep temporal order. max_normal caps 'normal'; max_per_class caps EACH attack label."""
    df = pd.read_csv(path, low_memory=False)
    assert len(df), f'{path} is empty'
    for c in num_cols + CAP_CAT + ['saddr', 'daddr', 'dport', 'stime', 'label']:
        if c not in df.columns:
            df[c] = 0 if c in num_cols or c in ('dport', 'stime') else ('normal' if c == 'label' else '-')
    df['stime'] = pd.to_numeric(df['stime'], errors='coerce').fillna(0)
    df = df.sort_values('stime', kind='stable').reset_index(drop=True)
    for c in num_cols:
        df[c] = pd.to_numeric(df[c], errors='coerce')
    df[num_cols] = df[num_cols].fillna(0).clip(lower=0)
    df['label'] = df['label'].fillna('normal').astype(str).str.strip().replace({'': 'normal'})
    if max_normal or max_per_class:
        rng = np.random.default_rng(seed)
        keep = []
        for lab, idx in df.groupby('label').groups.items():
            idx = np.asarray(idx)
            cap = max_normal if lab.lower() == 'normal' else max_per_class
            if cap and len(idx) > cap:
                idx = rng.choice(idx, size=cap, replace=False)
            keep.append(idx)
        df = df.loc[np.sort(np.concatenate(keep))].reset_index(drop=True)
    return df


def fit_featuriser(df, features='argus', drop_strong=False, top_cat=10):
    """Learn the featurisation on the TRAIN split only (log1p z-score + kept proto/state levels)."""
    base = CAP_NUM + (EXTRA_NUM if features == 'full' else [])
    strong = STRONG_FULL if features == 'full' else CAP_STRONG
    num = [c for c in base if not (drop_strong and c in strong)]
    xn = np.log1p(df[num].values.astype(np.float64))
    return dict(num=num, mean=xn.mean(0), std=xn.std(0) + 1e-6, features=features, drop_strong=drop_strong,
                cat_levels={c: list(df[c].astype(str).value_counts().index[:top_cat]) for c in CAP_CAT})


def transform(feat, df):
    """Fitted featuriser + one split's DataFrame -> the flow dict (features, labels, host ids, meta)."""
    xn = (np.log1p(df[feat['num']].values.astype(np.float64)) - feat['mean']) / feat['std']
    cols = []
    for c in CAP_CAT:
        s = df[c].astype(str)
        cols += [(s == lv).values for lv in feat['cat_levels'][c]] + [(~s.isin(feat['cat_levels'][c])).values]
    x = np.concatenate([xn, np.stack(cols, 1).astype(np.float64)], 1).astype(np.float32)
    y = (df['label'].str.lower() != 'normal').astype(np.int64).values
    n = len(df)
    codes, uniq = pd.factorize(pd.concat([df['saddr'].astype(str), df['daddr'].astype(str)], ignore_index=True))
    meta = df[['stime', 'saddr', 'daddr', 'dport'] + CAP_CAT + ['label']].copy()
    return dict(x=x, y=y, src_h=codes[:n], dst_h=codes[n:], n_hosts=len(uniq), meta=meta)


def to_graph(fl, dev):
    n = len(fl['y'])
    fid = np.arange(n)
    ei_fh = torch.as_tensor(np.stack([np.concatenate([fid, fid]),
                                      np.concatenate([fl['src_h'], fl['dst_h']])]).astype(np.int64))
    return dict(x=torch.as_tensor(fl['x']).to(dev), y=torch.as_tensor(fl['y']).to(dev),
                ei_fh=ei_fh.to(dev), ei_hf=ei_fh.flip(0).contiguous().to(dev), n_hosts=fl['n_hosts'])


# ----------------------------------------------------------------------------- model
class L34HostGAT(nn.Module):
    """flow -> host -> flow message passing (GATv2), `layers` rounds, then an MLP head.
    graph=False skips message passing: a flow-features-only MLP baseline with the same head."""
    def __init__(self, in_dim, hid=32, heads=4, layers=2, drop=0.3, graph=True):
        super().__init__()
        d = hid * heads
        self.graph, self.drop = graph, drop
        self.flow_in = nn.Linear(in_dim, d)
        self.host_token = nn.Parameter(torch.zeros(1, d))
        self.fh = nn.ModuleList([BiGAT(d, hid, heads, drop) for _ in range(layers)])
        self.hf = nn.ModuleList([BiGAT(d, hid, heads, drop) for _ in range(layers)])
        self.cls = nn.Sequential(nn.Linear(d, d), nn.ReLU(), nn.Dropout(drop), nn.Linear(d, 2))

    def forward(self, g):
        x = F.dropout(F.elu(self.flow_in(g['x'])), self.drop, self.training)
        if self.graph:
            h = self.host_token.expand(g['n_hosts'], -1)
            for fh, hf in zip(self.fh, self.hf):
                h = fh(x, h, g['ei_fh'])          # hosts aggregate their flows
                x = hf(h, x, g['ei_hf'])          # flows read back their src/dst host context
        return self.cls(x)


# ----------------------------------------------------------------------------- train
def run_once(g_tr, g_va, g_te, seed, a, dev):
    """Same recipe as method A's run_once: AdamW + warmup/cosine + grad clip + sqrt inverse-freq
    weights; epoch chosen by val AUC; decision threshold tuned on val and reused on test."""
    torch.manual_seed(seed); np.random.seed(seed)
    model = L34HostGAT(g_tr['x'].shape[1], a.hid, a.heads, a.layers, a.dropout, graph=a.views == 'l34').to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=1e-4)
    warm = max(0, a.warmup)
    def mult(ep):
        e = ep + 1
        if warm and e <= warm:
            return e / warm
        return 0.5 * (1 + math.cos(math.pi * min((e - warm) / max(1, a.epochs - warm), 1.0)))
    sched = torch.optim.lr_scheduler.LambdaLR(opt, mult)
    cnt = torch.bincount(g_tr['y'], minlength=2).float()
    w = (cnt.sum() / (2 * cnt.clamp(min=1))).sqrt().to(dev)

    def scores(g):                                    # val/test graphs live on CPU; moved only to score
        model.eval()
        gd = {k: (v.to(dev) if torch.is_tensor(v) else v) for k, v in g.items()}
        with torch.no_grad():
            out = model(gd).softmax(-1)[:, 1].cpu().numpy()
        del gd
        return out

    best, best_state, best_thr = -1.0, None, 0.5
    yv = g_va['y'].cpu().numpy()
    g_tr = {k: (v.to(dev) if torch.is_tensor(v) else v) for k, v in g_tr.items()}
    for ep in range(1, a.epochs + 1):
        model.train(); opt.zero_grad()
        loss = F.cross_entropy(model(g_tr), g_tr['y'], weight=w)
        loss.backward()
        if a.clip > 0:
            torch.nn.utils.clip_grad_norm_(model.parameters(), a.clip)
        opt.step(); sched.step()
        pv = scores(g_va)
        auc = roc_auc_score(yv, pv)
        if auc > best:
            thr, _ = _best_f1_threshold(yv, pv)
            best, best_thr = auc, thr
            best_state = {k: v.detach().clone() for k, v in model.state_dict().items()}
        if a.verbose and ep % 10 == 0:
            print(f'  ep {ep:3d} loss {loss.item():.4f} val AUC {auc:.4f} (best {best:.4f})', flush=True)
    model.load_state_dict(best_state)
    pt = scores(g_te)
    yt = g_te['y'].cpu().numpy()
    pred = (pt > best_thr).astype(int)
    res = dict(f1=f1_score(yt, pred, zero_division=0), auc=roc_auc_score(yt, pt), thr=best_thr, val_auc=best)
    return res, model, pt, pred


# ------------------------------------------------------------------- checkpoint / scoring
def save_checkpoint(path, model, feat, res, seed, a):
    torch.save({'format': 'unsw_l34_gat_v1', 'state_dict': {k: v.cpu() for k, v in model.state_dict().items()},
                'feat': feat, 'threshold': float(res['thr']), 'val_score': float(res['val_auc']),
                'in_dim': int(model.flow_in.in_features), 'hid': a.hid, 'heads': a.heads, 'layers': a.layers,
                'views': a.views, 'classes': CLASSES, 'best_seed': int(seed),
                'train_caps': dict(max_normal=a.max_normal, max_per_class=a.max_per_class)}, path)
    print(f'\nsaved checkpoint -> {path}\n  best seed {seed} | val AUC {res["val_auc"]:.4f} | '
          f'threshold {res["thr"]:.3f} | features {feat["features"]} | drop_strong {feat["drop_strong"]}')


def load_checkpoint(path, device='cpu'):
    return torch.load(path, map_location=device, weights_only=False)


def score_netflows_unsw(ckpt, netflows, device='cpu', threshold=None):
    """Score any netflows.csv (UNSW-prepared or a captured cluster session) with a saved method-B
    checkpoint. Labels in the file are ignored for scoring and only carried through in `label`."""
    dev = torch.device(device)
    feat = ckpt['feat']
    fl = transform(feat, read_flows(netflows, feat['num']))
    model = L34HostGAT(ckpt['in_dim'], ckpt['hid'], ckpt['heads'], ckpt['layers'],
                       graph=ckpt['views'] == 'l34').to(dev)
    model.load_state_dict(ckpt['state_dict']); model.eval()
    with torch.no_grad():
        p = model(to_graph(fl, dev)).softmax(-1)[:, 1].cpu().numpy()
    thr = float(ckpt['threshold'] if threshold is None else threshold)
    out = fl['meta'].copy()
    out['p_attack'] = p
    out['is_alert'] = p > thr
    out['pred'] = np.where(out['is_alert'], 'Attack', 'Normal')
    return out


# ----------------------------------------------------------------------------- main
def main():
    data = os.path.join(HERE, 'data')
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('--train', default=os.path.join(data, 'train', 'netflows.csv'))
    ap.add_argument('--val', default=os.path.join(data, 'val', 'netflows.csv'))
    ap.add_argument('--test', default=os.path.join(data, 'test', 'netflows.csv'))
    ap.add_argument('--features', default='argus', choices=['argus', 'full'])
    ap.add_argument('--views', default='l34', choices=['l34', 'none'], help='none = flow-only MLP baseline')
    ap.add_argument('--drop_strong', action='store_true', help='drop sttl/dttl (+ct_state_ttl in full mode)')
    ap.add_argument('--max_normal', type=int, default=100000, help='cap normal flows per split (0 = off)')
    ap.add_argument('--max_per_class', type=int, default=20000, help='cap EACH attack class per split (0 = off)')
    ap.add_argument('--hid', type=int, default=32)
    ap.add_argument('--heads', type=int, default=4)
    ap.add_argument('--layers', type=int, default=2)
    ap.add_argument('--dropout', type=float, default=0.3)
    ap.add_argument('--epochs', type=int, default=250)
    ap.add_argument('--lr', type=float, default=5e-3)
    ap.add_argument('--warmup', type=int, default=10)
    ap.add_argument('--clip', type=float, default=1.0)
    ap.add_argument('--seeds', default='0')
    ap.add_argument('--device', default='auto', choices=['auto', 'cpu', 'cuda'])
    ap.add_argument('--save', metavar='FILE', help='save the best-VAL seed as a checkpoint')
    ap.add_argument('--explain', metavar='DIR', help='write explanations.csv + figures for the test set (first seed)')
    a = ap.parse_args()
    seeds = [int(s) for s in a.seeds.split(',') if s.strip()]
    a.verbose = len(seeds) == 1
    dev = torch.device('cuda' if a.device == 'cuda' or (a.device == 'auto' and torch.cuda.is_available()) else 'cpu')
    print(f'device: {dev} | views {a.views} | features {a.features} | drop_strong {a.drop_strong}')

    base = CAP_NUM + (EXTRA_NUM if a.features == 'full' else [])
    dfs = {r: read_flows(p, base, a.max_normal, a.max_per_class) for r, p in
           (('train', a.train), ('val', a.val), ('test', a.test))}
    feat = fit_featuriser(dfs['train'], a.features, a.drop_strong)
    fls = {r: transform(feat, d) for r, d in dfs.items()}
    for r, fl in fls.items():
        print(f'  {r:<5} {len(fl["y"]):>8,} flows | {fl["n_hosts"]} hosts | attack rate {fl["y"].mean():.3f} | '
              f'{dict(fl["meta"]["label"].value_counts())}')
    print(f'  {len(feat["num"])} numeric features + proto/state one-hots = {fls["train"]["x"].shape[1]} inputs')
    gs = {r: to_graph(fl, dev if r == 'train' else torch.device('cpu')) for r, fl in fls.items()}

    rows, best = [], None
    for i, s in enumerate(seeds):
        res, model, pt, pred = run_once(gs['train'], gs['val'], gs['test'], s, a, dev)
        rows.append((res['f1'], res['auc']))
        print(f'[unsw {a.views}] seed {s}: test F1 {res["f1"]:.4f} | AUC {res["auc"]:.4f} | '
              f'thr {res["thr"]:.3f} | val AUC {res["val_auc"]:.4f}', flush=True)
        if i == 0:
            _per_class_report(fls['test']['meta']['label'].values, pred)
            if a.explain:
                write_explain(a.explain, fls['test']['meta'].reset_index(drop=True), np.arange(len(pt)),
                              fls['test']['y'], pt, pred, None, CLASSES, view=f'UNSW {a.views}')
        if best is None or res['val_auc'] > best[0]['val_auc']:
            best = (res, {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}, s)
    r = np.array(rows)
    if len(seeds) > 1:
        print(f'mean over {len(seeds)} seeds: F1 {r[:, 0].mean():.4f} +- {r[:, 0].std():.4f} | '
              f'AUC {r[:, 1].mean():.4f} +- {r[:, 1].std():.4f}')
    if a.save:
        res, state, s = best
        model = L34HostGAT(fls['train']['x'].shape[1], a.hid, a.heads, a.layers, a.dropout, graph=a.views == 'l34')
        model.load_state_dict(state)
        save_checkpoint(a.save, model, feat, res, s, a)


if __name__ == '__main__':
    main()

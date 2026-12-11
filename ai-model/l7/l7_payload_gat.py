"""
Method C: an L7-content GAT trained on the CSIC-2010 HTTP web-attack dataset.

Where method A's L7 view is only a destination-port proxy over a frozen service graph (no HTTP
content ever reaches the model), method C builds a graph *from the request line itself* and attends
over it - the "payload/URI-as-graph" idea (Payload-Level GAT, ICCS 2023; PWAGAT). It is trained on an
external benchmark (CSIC-2010) and then cross-applied to the cluster's own requests.csv, mirroring the
UNSW method-B bridge (../unsw/unsw_l34_gat.py).

  node types : method | path-segment | query-key | query-value | <REQ> (a per-request readout hub)
  edges      : sequential chain along the request line + <REQ> hub <-> every token  (GATv2, --layers)
  features   : token-type one-hot + char-class stats (len/digit/alpha/upper/special/non-ascii/entropy)
               + a hashing-trick embedding of the token string (fixed vocab -> cross-domain OOV safe)
  output     : per-request attack probability (binary: normal vs attack)

The BiGAT layer and the val-F1 threshold tuner are imported unchanged from ../two_view_hetero_gat.py,
so A/B/C differ only in data and graph shape. user_agent is deliberately NOT a feature (it is the
cluster's attack-label oracle, so using it would leak); request bodies are only present in CSIC, not in
Envoy logs, so cluster-side only URL/query content is visible (documented in l7/README.md).

Shared, leak-free request schema (both CSIC and cluster reduce to this):
  method , path , query , n_bytes , label          (user_agent excluded on purpose)

Usage (from ai-model/, with the venv)
  .venv/bin/python l7/prepare_csic.py                                    # once: raw -> l7/data/*
  .venv/bin/python l7/l7_payload_gat.py --seeds 0,1,2 --save model_l7.pt
  .venv/bin/python l7/l7_payload_gat.py --score session_test_*/dataset/requests.csv   # cross-domain
"""
import argparse, hashlib, math, os, re, sys
os.environ.setdefault('PYTORCH_CUDA_ALLOC_CONF', 'expandable_segments:True')
from collections import Counter
import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F
from sklearn.metrics import f1_score, roc_auc_score
from torch_geometric.data import Data
from torch_geometric.loader import DataLoader

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))                       # ai-model/ (method A's module)
from two_view_hetero_gat import BiGAT, _best_f1_threshold, _per_class_report   # noqa: E402

CLASSES = ['Normal', 'Attack']
TYPES = ['method', 'seg', 'key', 'val', 'req']                  # node-type vocabulary
N_TYPE = len(TYPES)
N_STATS = 7                                                     # char-class stats per token
IN_DIM = N_TYPE + N_STATS
HASH_BUCKETS = 4096
_SPECIAL = set("'\";()<>{}[]|&=%+*/\\:?#@!$^~`.-_,")


# ----------------------------------------------------------------------------- tokenizer / graph
def _charstats(tok):
    n = len(tok)
    if n == 0:
        return [0.0] * N_STATS
    cnt = Counter(tok)
    ent = -sum((v / n) * math.log2(v / n) for v in cnt.values())
    return [math.log1p(n),
            sum(c.isdigit() for c in tok) / n,
            sum(c.isalpha() for c in tok) / n,
            sum(c.isupper() for c in tok) / n,
            sum(c in _SPECIAL for c in tok) / n,
            sum(ord(c) > 127 for c in tok) / n,
            ent]


def _hash(tok):
    return int.from_bytes(hashlib.blake2b(tok.encode('utf-8', 'replace'), digest_size=4).digest(),
                          'little') % HASH_BUCKETS


def tokenize(method, path, query):
    """Ordered [(token, type_idx)] for one request line: method, path segments, query key/value pairs.
    POST bodies are folded into `query` by the readers, so param payloads become query tokens."""
    toks = [(str(method or '').strip().upper()[:8] or 'NONE', 0)]
    p = str(path if path is not None else '')
    if '?' in p and not query:                                 # query embedded in the path
        p, _, q_in = p.partition('?')
        query = q_in
    for seg in p.split('/'):
        if seg:
            toks.append((seg[:64], 1))
    q = str(query if query is not None else '')
    if q and q.lower() != 'nan':
        for kv in re.split(r'[&;]', q):
            if not kv:
                continue
            k, _, v = kv.partition('=')
            if k:
                toks.append((k[:64], 2))
            if v:
                toks.append((v[:128], 3))
    return toks


def build_data(method, path, query, label=0):
    """One request -> a PyG Data graph. Node 0 is the <REQ> readout hub."""
    nodes = [('<REQ>', 4)] + tokenize(method, path, query)
    n = len(nodes)
    feat = np.zeros((n, IN_DIM), np.float32)
    hid = np.empty(n, np.int64)
    for i, (t, ty) in enumerate(nodes):
        feat[i, ty] = 1.0
        feat[i, N_TYPE:] = _charstats(t)
        hid[i] = _hash(t)
    src, dst = [], []
    for i in range(2, n):                                      # chain between consecutive tokens
        src += [i - 1, i]; dst += [i, i - 1]
    for i in range(1, n):                                      # hub <-> every token
        src += [0, i]; dst += [i, 0]
    if not src:                                                # method-only request: self loop
        src, dst = [0], [0]
    mask = np.zeros(n, bool); mask[0] = True
    return Data(x=torch.from_numpy(feat), hash_id=torch.from_numpy(hid),
                edge_index=torch.tensor([src, dst], dtype=torch.long),
                y=torch.tensor([int(label)]), req_mask=torch.from_numpy(mask))


# ----------------------------------------------------------------------------- data readers
def _binlabel(s):
    return (pd.Series(s).fillna('normal').astype(str).str.strip().str.lower()
            .replace({'': 'normal', 'anomalous': 'attack', 'anom': 'attack'}))


def read_requests(path, max_normal=0, max_attack=0, seed=0):
    """Read either a shared-schema requests_l7.csv (method,path,query,label[,n_bytes]) OR a cluster
    requests.csv (method,path[,query],label,...). Returns a normalised frame with columns
    method,path,query,n_bytes,label(str),y(0/1) plus any passthrough meta (ts,caller_ip,...)."""
    df = pd.read_csv(path, low_memory=False)
    assert len(df), f'{path} is empty'
    col = {c.lower(): c for c in df.columns}
    out = pd.DataFrame(index=df.index)
    out['method'] = df[col['method']].astype(str) if 'method' in col else ''
    if 'query' in col:
        out['path'] = df[col['path']].astype(str) if 'path' in col else ''
        out['query'] = df[col['query']].astype(str)
    else:                                                      # split an embedded query out of path/url
        raw = df[col['path']].astype(str) if 'path' in col else df[col.get('url', col['method'])].astype(str)
        sp = raw.str.split('?', n=1, expand=True)
        out['path'] = sp[0]
        out['query'] = sp[1] if sp.shape[1] > 1 else ''
    out['query'] = out['query'].fillna('')
    out['n_bytes'] = pd.to_numeric(df[col['n_bytes']], errors='coerce').fillna(0) if 'n_bytes' in col else 0.0
    lab = df[col['label']] if 'label' in col else 'normal'
    out['label'] = pd.Series(lab, index=df.index).fillna('normal').astype(str).str.strip().replace({'': 'normal'})
    out['y'] = (_binlabel(lab) != 'normal').astype(np.int64).values
    for m in ('ts', 'caller_ip', 'callee_ip', 'callee_port', 'caller_service', 'callee_service'):
        if m in col:
            out[m] = df[col[m]].values
    if max_normal or max_attack:                               # cap for speed (keep order)
        rng = np.random.default_rng(seed)
        keep = []
        for y, idx in out.groupby('y').groups.items():
            idx = np.asarray(idx)
            cap = max_normal if y == 0 else max_attack
            if cap and len(idx) > cap:
                idx = rng.choice(idx, size=cap, replace=False)
            keep.append(idx)
        out = out.loc[np.sort(np.concatenate(keep))].reset_index(drop=True)
    return out


def frame_to_data(df):
    return [build_data(m, p, q, y) for m, p, q, y in
            zip(df['method'], df['path'], df['query'], df['y'])]


# ----------------------------------------------------------------------------- model
class L7PayloadGAT(nn.Module):
    def __init__(self, in_dim=IN_DIM, hid=32, heads=4, layers=2, drop=0.3, hash_buckets=HASH_BUCKETS):
        super().__init__()
        d = hid * heads
        self.drop = drop
        self.emb = nn.Embedding(hash_buckets, d)
        self.feat_in = nn.Linear(in_dim, d)
        self.gat = nn.ModuleList([BiGAT(d, hid, heads, drop) for _ in range(layers)])
        self.cls = nn.Sequential(nn.Linear(d, d), nn.ReLU(), nn.Dropout(drop), nn.Linear(d, 2))

    def forward(self, b):
        x = self.feat_in(b.x) + self.emb(b.hash_id)
        x = F.dropout(F.elu(x), self.drop, self.training)
        for g in self.gat:
            x = g(x, x, b.edge_index)                          # homogeneous token graph (xs=xd=x)
        return self.cls(x[b.req_mask])                         # per-request <REQ> readout -> logits


# ----------------------------------------------------------------------------- train
def _scores(model, loader, dev):
    model.eval()
    ps = []
    with torch.no_grad():
        for b in loader:
            ps.append(model(b.to(dev)).softmax(-1)[:, 1].cpu().numpy())
    return np.concatenate(ps) if ps else np.zeros(0)


def run_once(tr, va, te, yva, yte, seed, a, dev):
    """Mini-batch twin of method A/B's run_once: AdamW + warmup/cosine + grad clip + sqrt inverse-freq
    class weights; epoch chosen by val AUC; decision threshold tuned on val and reused on test."""
    torch.manual_seed(seed); np.random.seed(seed)
    model = L7PayloadGAT(IN_DIM, a.hid, a.heads, a.layers, a.dropout).to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=1e-4)
    warm = max(0, a.warmup)

    def mult(ep):
        e = ep + 1
        return e / warm if warm and e <= warm else \
            0.5 * (1 + math.cos(math.pi * min((e - warm) / max(1, a.epochs - warm), 1.0)))
    sched = torch.optim.lr_scheduler.LambdaLR(opt, mult)
    ytr = np.array([int(d.y) for d in tr.dataset])
    cnt = np.bincount(ytr, minlength=2).astype(np.float64)
    w = torch.tensor(np.sqrt(cnt.sum() / (2 * np.clip(cnt, 1, None))), dtype=torch.float32, device=dev)

    best, best_state, best_thr = -1.0, None, 0.5
    for ep in range(1, a.epochs + 1):
        model.train()
        for b in tr:
            b = b.to(dev); opt.zero_grad()
            loss = F.cross_entropy(model(b), b.y, weight=w)
            loss.backward()
            if a.clip > 0:
                torch.nn.utils.clip_grad_norm_(model.parameters(), a.clip)
            opt.step()
        sched.step()
        pv = _scores(model, va, dev)
        auc = roc_auc_score(yva, pv)
        if auc > best:
            thr, _ = _best_f1_threshold(yva, pv)
            best, best_thr = auc, thr
            best_state = {k: v.detach().clone() for k, v in model.state_dict().items()}
        if a.verbose and ep % 5 == 0:
            print(f'  ep {ep:3d} loss {loss.item():.4f} val AUC {auc:.4f} (best {best:.4f})', flush=True)
    model.load_state_dict(best_state)
    pt = _scores(model, te, dev)
    pred = (pt > best_thr).astype(int)
    res = dict(f1=f1_score(yte, pred, zero_division=0), auc=roc_auc_score(yte, pt),
               thr=best_thr, val_auc=best)
    return res, model, pt, pred


# ------------------------------------------------------------------- checkpoint / scoring
def save_checkpoint(path, model, res, seed, a):
    torch.save({'format': 'l7_payload_gat_v1',
                'state_dict': {k: v.cpu() for k, v in model.state_dict().items()},
                'in_dim': IN_DIM, 'hid': a.hid, 'heads': a.heads, 'layers': a.layers,
                'hash_buckets': HASH_BUCKETS, 'threshold': float(res['thr']),
                'val_score': float(res['val_auc']), 'classes': CLASSES, 'best_seed': int(seed),
                'train_caps': dict(max_normal=a.max_normal, max_attack=a.max_attack)}, path)
    print(f'\nsaved checkpoint -> {path}\n  best seed {seed} | val AUC {res["val_auc"]:.4f} | '
          f'threshold {res["thr"]:.3f}')


def load_checkpoint(path, device='cpu'):
    return torch.load(path, map_location=device, weights_only=False)


def score_requests_l7(ckpt, requests_csv, device='cpu', threshold=None, batch_size=1024,
                      max_normal=0, chunk=40000):
    """Score any requests file (shared-schema or a cluster requests.csv) with a saved method-C
    checkpoint. Returns a per-request DataFrame: meta (+ ts/caller_ip/... when present) +
    p_attack, is_alert, pred, label. Labels are carried through only, never used for scoring."""
    dev = torch.device(device)
    df = read_requests(requests_csv, max_normal=max_normal)
    model = L7PayloadGAT(ckpt['in_dim'], ckpt['hid'], ckpt['heads'], ckpt['layers'],
                         hash_buckets=ckpt['hash_buckets']).to(dev)
    model.load_state_dict(ckpt['state_dict']); model.eval()
    probs = np.empty(len(df), np.float32)
    for s in range(0, len(df), chunk):                         # chunk so huge files bound memory
        sub = df.iloc[s:s + chunk]
        loader = DataLoader(frame_to_data(sub), batch_size=batch_size)
        probs[s:s + len(sub)] = _scores(model, loader, dev)
    thr = float(ckpt['threshold'] if threshold is None else threshold)
    out = df.drop(columns=['y']).copy()
    out['p_attack'] = probs
    out['is_alert'] = probs > thr
    out['pred'] = np.where(out['is_alert'], 'Attack', 'Normal')
    return out


# ----------------------------------------------------------------------------- main
def main():
    data = os.path.join(HERE, 'data')
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('--train', default=os.path.join(data, 'train', 'requests_l7.csv'))
    ap.add_argument('--val', default=os.path.join(data, 'val', 'requests_l7.csv'))
    ap.add_argument('--test', default=os.path.join(data, 'test', 'requests_l7.csv'))
    ap.add_argument('--score', metavar='REQUESTS_CSV',
                    help='cross-domain: score a requests file with --load and print per-class detection')
    ap.add_argument('--load', default=None, help='checkpoint to use for --score (default: model_l7.pt)')
    ap.add_argument('--max_normal', type=int, default=60000, help='cap normal requests per split (0=off)')
    ap.add_argument('--max_attack', type=int, default=60000, help='cap attack requests per split (0=off)')
    ap.add_argument('--hid', type=int, default=32)
    ap.add_argument('--heads', type=int, default=4)
    ap.add_argument('--layers', type=int, default=2)
    ap.add_argument('--dropout', type=float, default=0.3)
    ap.add_argument('--epochs', type=int, default=40)
    ap.add_argument('--batch_size', type=int, default=1024)
    ap.add_argument('--lr', type=float, default=5e-3)
    ap.add_argument('--warmup', type=int, default=3)
    ap.add_argument('--clip', type=float, default=1.0)
    ap.add_argument('--seeds', default='0')
    ap.add_argument('--device', default='auto', choices=['auto', 'cpu', 'cuda'])
    ap.add_argument('--save', metavar='FILE', help='save the best-VAL seed as a checkpoint')
    a = ap.parse_args()
    dev = torch.device('cuda' if a.device == 'cuda' or (a.device == 'auto' and torch.cuda.is_available())
                       else 'cpu')

    if a.score:
        ck = load_checkpoint(a.load or os.path.join(os.path.dirname(HERE), 'model_l7.pt'), dev)
        out = score_requests_l7(ck, a.score, device=str(dev))
        print(f'scored {len(out):,} requests from {a.score}  (threshold {ck["threshold"]:.3f})')
        _per_class_report(out['label'].astype(str).values, out['is_alert'].values.astype(int))
        return

    seeds = [int(s) for s in a.seeds.split(',') if s.strip()]
    a.verbose = len(seeds) == 1
    print(f'device: {dev} | epochs {a.epochs} | batch {a.batch_size}')
    dfs = {r: read_requests(p, a.max_normal, a.max_attack) for r, p in
           (('train', a.train), ('val', a.val), ('test', a.test))}
    loaders, ys = {}, {}
    for r, d in dfs.items():
        print(f'  {r:<5} {len(d):>8,} requests | attack rate {d["y"].mean():.3f} | '
              f'{dict(d["label"].astype(str).str.lower().value_counts().head(8))}')
        loaders[r] = DataLoader(frame_to_data(d), batch_size=a.batch_size, shuffle=(r == 'train'))
        ys[r] = d['y'].values

    rows, best = [], None
    for i, s in enumerate(seeds):
        res, model, pt, pred = run_once(loaders['train'], loaders['val'], loaders['test'],
                                        ys['val'], ys['test'], s, a, dev)
        rows.append((res['f1'], res['auc']))
        print(f'[l7 C] seed {s}: test F1 {res["f1"]:.4f} | AUC {res["auc"]:.4f} | thr {res["thr"]:.3f} | '
              f'val AUC {res["val_auc"]:.4f}', flush=True)
        if i == 0:
            _per_class_report(dfs['test']['label'].astype(str).values, pred)
        if best is None or res['val_auc'] > best[0]['val_auc']:
            best = (res, {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}, s)
    r = np.array(rows)
    if len(seeds) > 1:
        print(f'mean over {len(seeds)} seeds: F1 {r[:, 0].mean():.4f} +- {r[:, 0].std():.4f} | '
              f'AUC {r[:, 1].mean():.4f} +- {r[:, 1].std():.4f}')
    if a.save:
        res, state, s = best
        model = L7PayloadGAT(IN_DIM, a.hid, a.heads, a.layers, a.dropout)
        model.load_state_dict(state)
        save_checkpoint(a.save, model, res, s, a)


if __name__ == '__main__':
    main()

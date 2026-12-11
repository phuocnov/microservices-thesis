"""
Ingest the CSIC-2010 HTTP dataset into the shared, leak-free request schema that method C trains on:

    method , path , query , n_bytes , label          (label: normal | attack)

CSIC-2010 ships in two shapes; this script handles both (place the files under l7/raw/):

  v1 (classic, raw HTTP request blocks, one request per blank-line-separated block):
      normalTrafficTraining.txt   normalTrafficTest.txt   anomalousTrafficTest.txt
      (a POST's body params are folded into `query`, so injection payloads become query tokens)

  v2 (a single CSV with columns incl. Method/URL/content and a class/label column):
      csic_database.csv  (or any *.csv in l7/raw/)

CSIC-2010 is public (tic.itefi.csic.es); it is NOT auto-downloaded (same policy as unsw/raw/). The union
of all requests is stratified-split 70/15/15 into l7/data/{train,val,test}/requests_l7.csv so each split
carries both classes (CSIC v1's training file is normal-only, hence a stratified union split rather than
reusing CSIC's own train/test partition).

Usage (from ai-model/):  .venv/bin/python l7/prepare_csic.py
"""
import argparse, glob, os, re, sys
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
REQ_LINE = re.compile(r'^(GET|POST|PUT|DELETE|HEAD|OPTIONS|PATCH|TRACE)\s+(\S+)\s+HTTP/\d', re.I)


def _split_url(url):
    """Absolute or relative URL -> (path, query). Drops scheme/host if present."""
    u = re.sub(r'^https?://[^/]+', '', url.strip())
    path, _, query = u.partition('?')
    return path or '/', query


def parse_v1_block(block):
    """One raw-request block -> dict(method,path,query,n_bytes) or None."""
    lines = block.splitlines()
    method = url = None
    content_len = 0
    body_idx = None
    for i, ln in enumerate(lines):
        m = REQ_LINE.match(ln)
        if m and method is None:
            method, url = m.group(1).upper(), m.group(2)
            continue
        if ln.lower().startswith('content-length:'):
            try:
                content_len = int(ln.split(':', 1)[1].strip())
            except ValueError:
                pass
        if ln.strip() == '' and body_idx is None and method is not None:
            body_idx = i + 1
    if method is None:
        return None
    path, query = _split_url(url)
    body = '\n'.join(lines[body_idx:]).strip() if body_idx and body_idx < len(lines) else ''
    if body:                                                   # fold POST params into query
        query = (query + '&' + body) if query else body
    return dict(method=method, path=path, query=query, n_bytes=float(content_len or len(body)))


def load_v1(raw):
    specs = [('normalTrafficTraining.txt', 'normal'), ('normalTrafficTest.txt', 'normal'),
             ('anomalousTrafficTest.txt', 'attack')]
    rows = []
    found = False
    for fname, label in specs:
        path = os.path.join(raw, fname)
        if not os.path.exists(path):
            continue
        found = True
        with open(path, encoding='utf-8', errors='replace') as f:
            text = f.read()
        blocks = re.split(r'\n\s*\n(?=(?:GET|POST|PUT|DELETE|HEAD|OPTIONS|PATCH|TRACE)\s)', text)
        n = 0
        for b in blocks:
            d = parse_v1_block(b)
            if d:
                d['label'] = label
                rows.append(d); n += 1
        print(f'  {fname:<28} -> {n:>7,} {label} requests')
    return (pd.DataFrame(rows), True) if found else (None, False)


def load_textcsv(raw):
    """A CSV with a single `text` column holding the full raw HTTP request + a `label` column
    (the common HuggingFace repackaging of CSIC-2010). Reuses parse_v1_block on each cell."""
    for path in sorted(glob.glob(os.path.join(raw, '*.csv'))):
        head = pd.read_csv(path, nrows=1)
        col = {c.lower().strip(): c for c in head.columns}
        if 'text' not in col:
            continue
        df = pd.read_csv(path, low_memory=False)
        lcol = col.get('label') or col.get('class')
        labs = (df[lcol].astype(str).str.strip().str.lower() if lcol
                else pd.Series(['normal'] * len(df)))
        atk = {'anomalous', 'anom', 'attack', 'malicious', '1'}
        rows = []
        for txt, lab in zip(df[col['text']].astype(str), labs):
            d = parse_v1_block(txt)
            if d:
                d['label'] = 'attack' if lab in atk else 'normal'
                rows.append(d)
        out = pd.DataFrame(rows)
        print(f'  {os.path.basename(path):<28} -> {len(out):>7,} requests '
              f'({(out["label"] == "attack").mean():.3f} attack)')
        return out, True
    return None, False


def load_v2(raw):
    csvs = [p for p in glob.glob(os.path.join(raw, '*.csv'))]
    if not csvs:
        return None, False
    path = csvs[0]
    df = pd.read_csv(path, low_memory=False)
    col = {c.lower().strip(): c for c in df.columns}
    def pick(*names):
        for n in names:
            if n in col:
                return df[col[n]]
        return None
    method = pick('method')
    url = pick('url', 'uri', 'path')
    assert method is not None and url is not None, f'{path}: need Method and URL columns, got {list(df.columns)}'
    pq = url.astype(str).map(_split_url)
    out = pd.DataFrame({'method': method.astype(str).str.upper(),
                        'path': [a for a, _ in pq], 'query': [b for _, b in pq]})
    body = pick('content', 'body', 'payload', 'post-data')
    if body is not None:
        b = body.fillna('').astype(str)
        out['query'] = np.where(b.str.len() > 0, out['query'].str.cat(b, sep='&').str.strip('&'), out['query'])
    cl = pick('content-length', 'length', 'n_bytes')
    out['n_bytes'] = pd.to_numeric(cl, errors='coerce').fillna(0) if cl is not None else 0.0
    lab = pick('label', 'class', 'classification', 'type')
    s = pd.Series(lab, index=df.index).fillna('normal').astype(str).str.strip().str.lower() \
        if lab is not None else pd.Series('normal', index=df.index)
    out['label'] = np.where(s.isin(['normal', 'valid', 'norm', '0', 'benign']), 'normal', 'attack')
    print(f'  {os.path.basename(path):<28} -> {len(out):>7,} requests '
          f'({(out["label"] == "attack").mean():.2f} attack)')
    return out, True


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('--raw', default=os.path.join(HERE, 'raw'))
    ap.add_argument('--out', default=os.path.join(HERE, 'data'))
    ap.add_argument('--pattern', default='70,15,15', help='train,val,test percentages')
    ap.add_argument('--seed', type=int, default=0)
    a = ap.parse_args()
    if not os.path.isdir(a.raw):
        sys.exit(f'no raw dir {a.raw}. Place CSIC-2010 files there (v1 .txt blocks or a .csv); '
                 f'source: https://www.tic.itefi.csic.es/dataset/')

    df, ok = load_v1(a.raw)
    if not ok:
        df, ok = load_textcsv(a.raw)
    if not ok:
        df, ok = load_v2(a.raw)
    if not ok or df is None or not len(df):
        sys.exit(f'no CSIC files found under {a.raw} (expected normalTraffic*.txt / anomalousTraffic*.txt '
                 f'or a *.csv). source: https://www.tic.itefi.csic.es/dataset/')

    df = df.dropna(subset=['method', 'path']).reset_index(drop=True)
    print(f'total {len(df):,} requests | {(df["label"] == "attack").mean():.3f} attack')

    tr, va, te = (float(x) for x in a.pattern.split(','))
    rng = np.random.default_rng(a.seed)
    parts = {'train': [], 'val': [], 'test': []}
    for lab, idx in df.groupby('label').groups.items():        # stratified so every split has both classes
        idx = rng.permutation(np.asarray(idx))
        n = len(idx); i1 = int(n * tr / 100); i2 = i1 + int(n * va / 100)
        parts['train'].append(idx[:i1]); parts['val'].append(idx[i1:i2]); parts['test'].append(idx[i2:])
    for split, chunks in parts.items():
        sub = df.loc[np.sort(np.concatenate(chunks))].reset_index(drop=True)
        d = os.path.join(a.out, split); os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, 'requests_l7.csv')
        sub[['method', 'path', 'query', 'n_bytes', 'label']].to_csv(dst, index=False)
        print(f'  {split:<5} {len(sub):>7,} -> {dst}  ({(sub["label"] == "attack").mean():.3f} attack)')


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
"""Executable late-fusion detector: L3/4 (pcap) + L7 (Istio logs) -> (client, window) stack.

This serves the thesis's **current method** -- two independently trained GATs combined by a
score-level logistic stacker (Method C), see `l7/fuse.py` and `l7/README.md`:

    L3/4 view : two_view_hetero_gat.py --views l34  (model_l34.pt)  scored over netflows (pcap->Argus)
    L7   view : l7_payload_gat.py on CSIC-2010       (model_l7.pt)   scored over requests (Istio logs)
    fusion    : LogisticRegression over [p_l34_max,p_l34_mean,p_l7_max,p_l7_mean,has_l34,has_l7],
                aligned per (client-IP, time-window) bucket, exported by `fuse.py --save-fusion`.

Unlike `live_detect.py` (single pcap-only checkpoint, Method A), this reads the microservice
system's **Istio access logs** as the live L7 input and fuses them with the L3/4 view.

Two ways to run
---------------
ONE-SHOT (offline / testing / batch): score explicit files once and print the fused buckets.
    python live_detect_fused.py --fusion model_fused.pkl \
        --netflows some/netflows.csv --logs 'some/logs/*.log'        # L7 from raw Istio logs
    python live_detect_fused.py --fusion model_fused.pkl \
        --netflows some/netflows.csv --requests some/requests.csv    # L7 from a prebuilt requests.csv

WATCH (in-cluster live loop): each --interval, score newly-rotated pcaps + newly-appended Istio
log lines, fuse, and emit alerts.
    python live_detect_fused.py --fusion model_fused.pkl --watch \
        --pcap-dir /cap --log-dir /logs --alerts /alerts/fused_alerts.csv

The `model_fused.pkl` carries the two checkpoint paths; override with --model-l34 / --model-l7.
Live buckets are unlabeled: we report alert counts/scores, not accuracy (launch a known attack).
"""
import argparse
import csv
import glob
import json
import os
import sys
import tempfile
import time

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import two_view_hetero_gat as tv            # noqa: E402  L3/4 encoder + score_netflows
import build_dataset as bd                  # noqa: E402  Istio-log parse helpers
import live_detect as ld                    # noqa: E402  pcap -> Argus extraction (reused)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'l7'))
import l7_payload_gat as lp                 # noqa: E402  L7 encoder + score_requests_l7
import fuse as fz                           # noqa: E402  build_table + FEATS (shared with offline)


# ----------------------------------------------------------------------------- L7: Istio logs
def parse_istio_logs(log_files):
    """Light live reader: Envoy JSON access-log lines -> request rows for the L7 model.

    Reuses build_dataset's field parsing but needs NO pod snapshots or labels (unlike the full
    build_dataset.parse_logs): the L7 payload model only consumes method/path/query, and fusion
    only needs caller_ip + ts. Keeps the same de-dup rule (inbound/gateway/malformed/passthrough)
    so a request is counted once, not also as its client-side outbound twin.
    Returns a DataFrame[method, path, query, n_bytes, caller_ip, ts, label='normal'] (ts = ISO UTC).
    """
    rows = []
    for path in log_files:
        with open(path, errors='replace') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    j = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(j, dict) or 'upstream_cluster' not in j:
                    continue
                try:
                    ts = bd.parse_ts(j['ts'])
                except Exception:
                    continue
                # parse_ts can RETURN NaT (not raise) for a malformed/missing ts; keeping it would
                # become the string 'NaT', and build_table's astype('int64') turns that into
                # INT64_MIN -> a garbage (client, -153722868) window. Drop the request instead.
                if ts is None or pd.isna(ts):
                    continue
                method = j.get('method')
                # http records only: a method + a path are what the L7 model tokenises
                if method in (None, '-'):
                    continue
                direction = bd.classify(j.get('upstream_cluster', ''))
                gateway = bd._is_gateway(j)
                malformed = (not j.get('upstream_cluster')
                             and j.get('response_flags') not in ('-', None))
                keep = (direction == 'inbound' or gateway or malformed
                        or direction in ('passthrough', 'blackhole'))
                if not keep:
                    continue
                caller_ip, _ = bd.strip_port(j.get('downstream_remote_addr', ''))
                raw_path = j.get('path') or ''
                if '?' in raw_path:
                    p, q = raw_path.split('?', 1)
                else:
                    p, q = raw_path, ''
                rows.append(dict(method=method, path=p, query=q,
                                 n_bytes=bd._num(j.get('bytes_rx')) + bd._num(j.get('bytes_tx')),
                                 caller_ip=caller_ip, ts=ts.isoformat(), label='normal'))
    return pd.DataFrame(rows, columns=['method', 'path', 'query', 'n_bytes', 'caller_ip', 'ts', 'label'])


def score_l7(ck7, requests_df, device):
    """Score a request DataFrame with the L7 checkpoint (writes a temp CSV so we reuse the exact
    read_requests + score_requests_l7 path used offline). Returns [] -> empty frame safely."""
    if requests_df is None or not len(requests_df):
        return pd.DataFrame()
    with tempfile.NamedTemporaryFile('w', suffix='.csv', delete=False) as tf:
        requests_df.to_csv(tf.name, index=False)
        path = tf.name
    try:
        return lp.score_requests_l7(ck7, path, device=device)
    finally:
        os.unlink(path)


# ----------------------------------------------------------------------------- fusion
def build_spec(a):
    """Build the fusion spec. Two modes:
      * trained stacker  -- --fusion <pkl> from `fuse.py --save-fusion` (rule='stack'); the pkl
        also carries the two checkpoint paths + window.
      * no-training rule -- when no pkl exists yet (the stacker needs a labeled session to fit):
        'or'   alert if EITHER view alerts at its own trained threshold (default; works out of the box)
        'mean' alert if the mean of present views' p_max exceeds --mean-thr
      --model-l34/--model-l7/--window override whatever the pkl carries.
    """
    spec = {}
    if a.fusion and os.path.exists(a.fusion):
        import joblib
        f = joblib.load(a.fusion)
        assert f.get('feats') == fz.FEATS, f'fusion feats {f.get("feats")} != current FEATS {fz.FEATS}'
        spec.update(rule='stack', clf=f['clf'], stack_thr=f['stack_thr'],
                    window=f['window'], m34=f['model_l34'], m7=f['model_l7'])
    else:
        if a.fusion and a.fusion != 'model_fused.pkl':
            print(f'note: {a.fusion} not found -> falling back to rule-based fusion ({a.rule})', flush=True)
        spec.update(rule=(a.rule if a.rule != 'stack' else 'or'), mean_thr=a.mean_thr,
                    window=60.0, m34=a.model_l34, m7=a.model_l7)
    if a.model_l34:
        spec['m34'] = a.model_l34
    if a.model_l7:
        spec['m7'] = a.model_l7
    if a.window is not None:
        spec['window'] = a.window
    assert spec.get('m34') and spec.get('m7'), \
        'need L3/4 + L7 checkpoints: a --fusion pkl that carries them, or --model-l34/--model-l7'
    return spec


def fuse_window(l34, l7, spec, window):
    """Align the two scored views into (client, window) buckets and fuse them per spec['rule'].
    Reuses fuse.build_table so the live bucketing is byte-for-byte the offline evaluation's."""
    if l34 is None:
        l34 = pd.DataFrame(columns=['saddr', 'stime', 'p_attack', 'is_alert', 'label'])
    if l7 is None or not len(l7):
        l7 = pd.DataFrame(columns=['caller_ip', 'ts', 'p_attack', 'is_alert', 'label'])
    tbl = fz.build_table(l34, l7, window)
    if not len(tbl):
        return tbl
    tbl = tbl.copy()
    rule = spec['rule']
    if rule == 'stack':
        p = spec['clf'].predict_proba(tbl[fz.FEATS].values)[:, 1]
        tbl['p_fused'] = p
        tbl['alert_fused'] = (p > spec['stack_thr']).astype(int)
    elif rule == 'mean':
        s = tbl['p_l34_max'] * tbl['has_l34'] + tbl['p_l7_max'] * tbl['has_l7']
        p = s / np.clip(tbl['has_l34'] + tbl['has_l7'], 1, None)
        tbl['p_fused'] = p
        tbl['alert_fused'] = (p > spec['mean_thr']).astype(int)
    else:  # 'or' -- alert if either single view fired at its own trained threshold
        tbl['p_fused'] = tbl[['p_l34_max', 'p_l7_max']].max(axis=1)
        tbl['alert_fused'] = ((tbl['alert_l34'] + tbl['alert_l7']) > 0).astype(int)
    return tbl


# ----------------------------------------------------------------------------- output
ALERT_COLS = ['client', 'win', 'p_fused', 'attack_class', 'p_l34_max', 'p_l7_max',
              'has_l34', 'has_l7', 'alert_l34', 'alert_l7']


def emit(tbl, alerts_csv, feed, top, window):
    al = tbl[tbl['alert_fused'] == 1] if len(tbl) else tbl
    rate = len(al) / max(len(tbl), 1)
    ts = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    print(f'[{ts}] {len(tbl):,} (client,{window:g}s) buckets | {len(al):,} fused alerts ({rate:.1%})',
          flush=True)
    for r in al.sort_values('p_fused', ascending=False).head(top).itertuples(index=False):
        d = dict(r._asdict()) if hasattr(r, '_asdict') else {}
        print(f"    ALERT client={d.get('client')} win={d.get('win')} p_fused={d.get('p_fused', 0):.3f} "
              f"class={d.get('attack_class')} L3/4={d.get('p_l34_max', 0):.2f} L7={d.get('p_l7_max', 0):.2f}",
              flush=True)
    if alerts_csv and len(al):
        cols = [c for c in ALERT_COLS if c in al.columns]
        new = not os.path.exists(alerts_csv) or os.path.getsize(alerts_csv) == 0
        os.makedirs(os.path.dirname(alerts_csv) or '.', exist_ok=True)
        with open(alerts_csv, 'a', newline='') as f:
            w = csv.writer(f)
            if new:
                w.writerow(['detected_at'] + cols)
            for r in al[cols].itertuples(index=False):
                w.writerow([time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())] + list(r))
    # feed: EVERY bucket this tick (benign + alert) as JSONL, for the live dashboard
    if feed and len(tbl):
        os.makedirs(os.path.dirname(feed) or '.', exist_ok=True)
        with open(feed, 'a') as f:
            for r in tbl.itertuples(index=False):
                d = dict(r._asdict()) if hasattr(r, '_asdict') else {}
                f.write(json.dumps({
                    't': ts,
                    'client': d.get('client'),
                    'win': int(d.get('win', 0)),
                    'wstart': int(round(float(d.get('win', 0)) * window)),  # window-start epoch (s)
                    'p_fused': round(float(d.get('p_fused', 0)), 4),
                    'p_l34': round(float(d.get('p_l34_max', 0)), 4),
                    'p_l7': round(float(d.get('p_l7_max', 0)), 4),
                    'has_l34': int(d.get('has_l34', 0)),
                    'has_l7': int(d.get('has_l7', 0)),
                    'alert': int(d.get('alert_fused', 0)),
                    'cls': d.get('attack_class', 'normal'),
                }) + '\n')


# ----------------------------------------------------------------------------- inputs
def l34_from_netflows(ck34, netflows, device, thr):
    if not netflows:
        return None
    return tv.score_netflows(ck34, netflows, device=device, threshold=thr)


def l7_from_sources(ck7, requests_csv, log_files, device):
    if requests_csv:
        return lp.score_requests_l7(ck7, requests_csv, device=device)
    if log_files:
        return score_l7(ck7, parse_istio_logs(log_files), device)
    return pd.DataFrame()


# ----------------------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--fusion', default=os.environ.get('FUSION', 'model_fused.pkl'),
                    help='trained stacker from `fuse.py --save-fusion`; if absent, falls back to --rule')
    ap.add_argument('--rule', default='or', choices=['stack', 'mean', 'or'],
                    help='fusion when no stacker pkl: or (either view) | mean (avg p) [default: or]')
    ap.add_argument('--mean-thr', type=float, default=0.5, help='threshold for --rule mean')
    ap.add_argument('--model-l34', help='L3/4 checkpoint (needed for rule mode; overrides pkl)')
    ap.add_argument('--model-l7', help='L7 checkpoint (needed for rule mode; overrides pkl)')
    ap.add_argument('--device', default=os.environ.get('DEVICE', 'cpu'), choices=['cpu', 'cuda'])
    ap.add_argument('--window', type=float, help='override the fusion window (s)')
    ap.add_argument('--alerts', default=os.environ.get('ALERTS', ''), help='append fused alerts to this CSV')
    ap.add_argument('--feed', default=os.environ.get('FEED', ''),
                    help='append EVERY bucket (benign+alert) to this JSONL, for live_dashboard.py')
    ap.add_argument('--top', type=int, default=5)
    # one-shot inputs
    ap.add_argument('--netflows', help='one-shot: L3/4 netflows.csv to score')
    ap.add_argument('--requests', help='one-shot: a prebuilt requests.csv for the L7 view')
    ap.add_argument('--logs', help="one-shot: glob of raw Istio access-log files for the L7 view")
    # watch mode
    ap.add_argument('--watch', action='store_true', help='continuous in-cluster loop')
    ap.add_argument('--pcap-dir', default=os.environ.get('PCAP_DIR', '/cap'))
    ap.add_argument('--log-dir', default=os.environ.get('LOG_DIR', '/logs'))
    ap.add_argument('--interval', type=float, default=float(os.environ.get('INTERVAL', '15')))
    ap.add_argument('--grace', type=float, default=float(os.environ.get('GRACE', '10')))
    ap.add_argument('--argus', default=os.environ.get('ARGUS_MODE', 'native'), choices=['native', 'docker'])
    ap.add_argument('--argus-image', default=os.environ.get('FLOWTOOLS_IMG', 'flowtools:local'))
    a = ap.parse_args()

    spec = build_spec(a)
    window = float(spec['window'])
    m34, m7 = spec['m34'], spec['m7']
    assert os.path.exists(m34), f'no L3/4 checkpoint: {m34}'
    assert os.path.exists(m7), f'no L7 checkpoint: {m7}'
    ck34 = tv.load_checkpoint(m34, device=a.device)
    ck7 = lp.load_checkpoint(m7, device=a.device)
    cut = f'stack_thr {spec["stack_thr"]:.3f}' if spec['rule'] == 'stack' else f'rule={spec["rule"]}'
    print(f'fused detector | window {window:g}s | {cut} | '
          f'L3/4 thr {ck34["threshold"]:.3f} | L7 thr {ck7["threshold"]:.3f}', flush=True)

    if not a.watch:                                     # ---- one-shot ----
        log_files = sorted(glob.glob(a.logs)) if a.logs else []
        l34 = l34_from_netflows(ck34, a.netflows, a.device, ck34['threshold'])
        l7 = l7_from_sources(ck7, a.requests, log_files, a.device)
        print(f'L3/4 rows {0 if l34 is None else len(l34):,} | L7 rows {len(l7):,}', flush=True)
        tbl = fuse_window(l34, l7, spec, window)
        emit(tbl, a.alerts or None, a.feed or None, a.top, window)
        return

    # ---- watch: score new pcaps + newly-appended Istio log lines each tick ----
    print(f'watching pcaps={a.pcap_dir} logs={a.log_dir} every {a.interval:g}s', flush=True)
    processed, offsets = set(), {}
    for p in glob.glob(os.path.join(a.pcap_dir, '*.pcap')):   # skip existing backlog on start
        processed.add(os.path.basename(p))
    for lf in glob.glob(os.path.join(a.log_dir, '*')):
        offsets[lf] = os.path.getsize(lf) if os.path.isfile(lf) else 0
    while True:
        # L3/4: completed pcaps -> netflows via the reused live_detect extractor
        batch = ld.ready_pcaps(a.pcap_dir, a.grace, processed)
        l34 = None
        if batch:
            for p in batch:
                processed.add(os.path.basename(p))
            l34, _ = ld.score_pcaps(ck34, batch, a.argus, a.argus_image, a.device, ck34['threshold'])
        # L7: only the Istio log bytes appended since last tick
        new_rows = []
        for lf in sorted(glob.glob(os.path.join(a.log_dir, '*'))):
            if not os.path.isfile(lf):
                continue
            off = offsets.get(lf, 0)
            size = os.path.getsize(lf)
            if size < off:                                    # file rotated/truncated
                off = 0
            if size > off:
                with open(lf, errors='replace') as fh:
                    fh.seek(off)
                    chunk = fh.read()
                offsets[lf] = size
                tmp = os.path.join(tempfile.gettempdir(), 'fused_l7_chunk.log')
                with open(tmp, 'w') as t:
                    t.write(chunk)
                dfc = parse_istio_logs([tmp])
                if len(dfc):
                    new_rows.append(dfc)
        l7 = score_l7(ck7, pd.concat(new_rows, ignore_index=True) if new_rows else None, a.device)
        if (l34 is not None and len(l34)) or len(l7):
            emit(fuse_window(l34, l7, spec, window), a.alerts or None, a.feed or None, a.top, window)
        time.sleep(a.interval)


if __name__ == '__main__':
    main()

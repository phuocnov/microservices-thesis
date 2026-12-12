"""
Convert the raw UNSW-NB15 CSVs (UNSW-NB15_1..4.csv, no header, 49 columns, with IPs) into
train / val / test `netflows.csv` files in the SAME schema that 04_pcap_to_flows.sh writes for
the captured Online Boutique sessions. Because both come from Argus, the 20 numeric flow
features + proto/state line up one-to-one, so a model trained on either can score the other.

Split: blocked temporal split. Flows are sorted by start time, cut into contiguous blocks of
--block flows, and the blocks are dealt out in a repeating 6/2/2 pattern (train/val/test).
Each block is time-local (so the per-split host graph stays realistic), and every attack class
shows up in all three splits (a single 60/20/20 cut by time would leave classes out).

Usage
  ../.venv/bin/python prepare_unsw.py                       # raw/ -> data/{train,val,test}/netflows.csv
  ../.venv/bin/python prepare_unsw.py --raw raw --out data --block 20000
"""
import argparse, glob, os
import numpy as np
import pandas as pd

# the 49 columns of the raw UNSW-NB15 files (UNSW-NB15_features.csv)
COLS = ['srcip', 'sport', 'dstip', 'dsport', 'proto', 'state', 'dur', 'sbytes', 'dbytes', 'sttl', 'dttl',
        'sloss', 'dloss', 'service', 'Sload', 'Dload', 'Spkts', 'Dpkts', 'swin', 'dwin', 'stcpb', 'dtcpb',
        'smeansz', 'dmeansz', 'trans_depth', 'res_bdy_len', 'Sjit', 'Djit', 'Stime', 'Ltime', 'Sintpkt',
        'Dintpkt', 'tcprtt', 'synack', 'ackdat', 'is_sm_ips_ports', 'ct_state_ttl', 'ct_flw_http_mthd',
        'is_ftp_login', 'ct_ftp_cmd', 'ct_srv_src', 'ct_srv_dst', 'ct_dst_ltm', 'ct_src_ltm',
        'ct_src_dport_ltm', 'ct_dst_sport_ltm', 'ct_dst_src_ltm', 'attack_cat', 'Label']

# raw name -> captured netflows.csv name (04_pcap_to_flows.sh schema)
RENAME = {'srcip': 'saddr', 'dstip': 'daddr', 'dsport': 'dport', 'Stime': 'stime', 'Sload': 'sload',
          'Dload': 'dload', 'Spkts': 'spkts', 'Dpkts': 'dpkts', 'Sjit': 'sjit', 'Djit': 'djit',
          'Sintpkt': 'sintpkt', 'Dintpkt': 'dintpkt', 'Ltime': 'ltime'}

# exactly the captured schema, in its column order
CAPTURED = ['stime', 'dur', 'proto', 'saddr', 'sport', 'daddr', 'dport', 'state', 'spkts', 'dpkts',
            'sbytes', 'dbytes', 'sttl', 'dttl', 'swin', 'dwin', 'sload', 'dload', 'sloss', 'dloss',
            'smeansz', 'dmeansz', 'sjit', 'djit', 'tcprtt', 'synack', 'ackdat']
# UNSW-only extras (Bro/Argus derived), kept for the in-domain `--features full` mode only
EXTRA = ['sintpkt', 'dintpkt', 'trans_depth', 'res_bdy_len', 'is_sm_ips_ports', 'ct_state_ttl',
         'ct_flw_http_mthd', 'is_ftp_login', 'ct_ftp_cmd', 'ct_srv_src', 'ct_srv_dst', 'ct_dst_ltm',
         'ct_src_ltm', 'ct_src_dport_ltm', 'ct_dst_sport_ltm', 'ct_dst_src_ltm']

LABEL_FIX = {'backdoors': 'backdoor'}       # same class spelled two ways in the raw files


def _port(s):
    """Ports are mostly decimal, but some are hex ('0x000b') or '-'. -> int (unknown = 0)."""
    s = s.astype(str).str.strip()
    hexm = s.str.startswith('0x')
    out = pd.to_numeric(s.where(~hexm), errors='coerce')
    out[hexm] = s[hexm].map(lambda v: int(v, 16))
    return out.fillna(0).astype(np.int64)


def load_raw(raw_dir):
    files = sorted(glob.glob(os.path.join(raw_dir, 'UNSW-NB15_[0-9].csv')))
    assert files, f'no UNSW-NB15_<n>.csv in {raw_dir}'
    parts = []
    for f in files:
        print(f'  reading {f}')
        parts.append(pd.read_csv(f, header=None, names=COLS, encoding='utf-8-sig', low_memory=False))
    df = pd.concat(parts, ignore_index=True).rename(columns=RENAME)
    df['sport'], df['dport'] = _port(df['sport']), _port(df['dport'])
    for c in CAPTURED[1:] + EXTRA:
        if c not in ('proto', 'saddr', 'daddr', 'state', 'sport', 'dport'):
            df[c] = pd.to_numeric(df[c].astype(str).str.strip().replace({'': None}), errors='coerce').fillna(0)
    df['stime'] = pd.to_numeric(df['stime'], errors='coerce').fillna(0)
    cat = df['attack_cat'].fillna('').astype(str).str.strip().str.lower().replace(LABEL_FIX)
    is_atk = pd.to_numeric(df['Label'], errors='coerce').fillna(0).astype(int) == 1
    df['label'] = np.where(is_atk, cat.replace({'': 'attack'}), 'normal')
    for c in ('proto', 'state', 'saddr', 'daddr'):
        df[c] = df[c].astype(str).str.strip()
    return df[CAPTURED + EXTRA + ['label']]


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument('--raw', default=os.path.join(here, 'raw'))
    ap.add_argument('--out', default=os.path.join(here, 'data'))
    ap.add_argument('--block', type=int, default=20000, help='flows per contiguous time block')
    ap.add_argument('--pattern', default='6,2,2', help='train,val,test blocks per cycle')
    a = ap.parse_args()

    df = load_raw(a.raw)
    df = df.sort_values('stime', kind='stable').reset_index(drop=True)
    print(f'{len(df):,} flows | {df["saddr"].nunique()} src hosts | labels:\n'
          f'{df["label"].value_counts().to_string()}')

    tr, va, te = (int(x) for x in a.pattern.split(','))
    cycle = np.array(['train'] * tr + ['val'] * va + ['test'] * te)
    block = np.arange(len(df)) // a.block
    split = cycle[block % len(cycle)]

    classes = sorted(df['label'].unique())
    counts = pd.crosstab(df['label'], split)[['train', 'val', 'test']]
    print('\nper-split label counts:\n' + counts.to_string())
    missing = [(c, s) for c in classes for s in ('train', 'val', 'test') if counts.loc[c, s] == 0]
    for c, s in missing:
        print(f'WARN: class {c!r} has no flows in {s}')

    for s in ('train', 'val', 'test'):
        d = os.path.join(a.out, s)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, 'netflows.csv')
        df[split == s].to_csv(path, index=False)
        print(f'wrote {path}  ({int((split == s).sum()):,} flows)')


if __name__ == '__main__':
    main()

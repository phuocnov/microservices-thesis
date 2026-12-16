#!/usr/bin/env python3
"""Live detection dashboard for the clab demo -- a dependency-free web view of the fused detector.

It tails the JSONL feed that `live_detect_fused.py --feed` writes (every (client, window) bucket each
tick, benign + alert) and renders, auto-refreshing in the browser:
  * stat tiles  : buckets seen, active alerts, distinct attacker clients, last update
  * per client  : max p_l34 / p_l7 / p_fused as bars (the "trong so danh gia tan cong")
  * recent buckets : newest (client, window) buckets with the same three bars, alerts highlighted

Usage (after `./vm/capture_and_detect.sh` is running and writing the feed):
    ./live_dashboard.py --feed clab-run/fused_feed.jsonl          # http://127.0.0.1:8080
    ./live_dashboard.py --feed clab-run/fused_feed.jsonl --port 9090 --host 0.0.0.0

Only the Python standard library is used, so it runs under the repo venv or any python3.
"""
import argparse
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FEED = 'clab-run/fused_feed.jsonl'
MAX_LINES = 200000      # read ~the whole session feed (a demo feed is tiny); cap guards a runaway file
MAX_ROWS = 40           # recent buckets shown

PAGE = r"""<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Live Detection — clab</title>
<style>
:root{--bg:#0d1117;--panel:#161b22;--line:#30363d;--fg:#e6edf3;--mut:#8b949e;
      --l34:#4c8bf5;--l7:#f5a623;--ok:#30a46c;--alert:#e5484d}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
  font:14px/1.5 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,Arial}
header{display:flex;align-items:baseline;gap:12px;padding:14px 20px;border-bottom:1px solid var(--line)}
h1{font-size:17px;margin:0;font-weight:650}#status{margin-left:auto;color:var(--mut);font-size:12px}
.wrap{padding:16px 20px;max-width:1100px;margin:0 auto}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:18px}
.tile{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.tile .n{font-size:26px;font-weight:700}.tile .k{color:var(--mut);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
.tile.hot .n{color:var(--alert)}
h2{font-size:13px;color:var(--mut);text-transform:uppercase;letter-spacing:.05em;margin:18px 0 8px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:middle}
th{color:var(--mut);font-weight:550;font-size:12px}tr.alert td{background:rgba(229,72,77,.09)}
.mono{font-variant-numeric:tabular-nums;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.tag{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;border:1px solid var(--line);color:var(--mut)}
.tag.atk{border-color:var(--alert);color:var(--alert)}
.bars{display:flex;flex-direction:column;gap:3px;min-width:220px}
.row{display:flex;align-items:center;gap:6px}.row .lab{width:38px;color:var(--mut);font-size:11px}
.bar{flex:1;height:9px;background:#21262d;border-radius:5px;overflow:hidden}
.fill{height:100%;border-radius:5px}.fill.l34{background:var(--l34)}.fill.l7{background:var(--l7)}
.fill.fz{background:var(--ok)}.fill.fz.a{background:var(--alert)}
.val{width:40px;text-align:right;font-size:11px}.dim{opacity:.35}
.empty{color:var(--mut);padding:40px;text-align:center}
</style></head><body>
<header><h1>🛰️ Live Detection — cụm <span class="mono">clab</span></h1>
<span id="status">đang kết nối…</span></header>
<div class="wrap">
  <div class="tiles">
    <div class="tile"><div class="n mono" id="t-buckets">—</div><div class="k">Bucket đang theo dõi</div></div>
    <div class="tile" id="tile-alerts"><div class="n mono" id="t-alerts">—</div><div class="k">Bucket cảnh báo (phiên)</div></div>
    <div class="tile" id="tile-atk"><div class="n mono" id="t-atk">—</div><div class="k">Máy tấn công (client)</div></div>
    <div class="tile"><div class="n mono" id="t-upd">—</div><div class="k">Cập nhật lúc</div></div>
  </div>
  <h2>Theo máy (client) — trọng số đánh giá tấn công (đỉnh phiên)</h2>
  <table><thead><tr><th>Client</th><th>Lớp</th><th>Bucket</th><th>Trọng số (max)</th></tr></thead>
    <tbody id="clients"></tbody></table>
  <h2>Bucket gần nhất</h2>
  <table><thead><tr><th>Client</th><th>Cửa sổ</th><th>Lớp</th><th>L3/4 · L7 · Fused</th></tr></thead>
    <tbody id="buckets"></tbody></table>
  <div class="empty" id="empty" style="display:none">Chưa có dữ liệu — hãy chạy <span class="mono">./vm/capture_and_detect.sh</span> và bắt đầu tấn công.</div>
</div>
<script>
const pct = v => Math.max(0, Math.min(100, Math.round(v*100)));
function bars(r){
  const f = (k,cls,v,extra='')=>`<div class="row ${v>0?'':'dim'}"><span class="lab">${k}</span>
    <div class="bar"><div class="fill ${cls} ${extra}" style="width:${pct(v)}%"></div></div>
    <span class="val mono">${v.toFixed(2)}</span></div>`;
  return `<div class="bars">${f('L3/4','l34',r.p_l34)}${f('L7','l7',r.p_l7)}${f('Fus','fz',r.p_fused,r.alert?'a':'')}</div>`;
}
const clsTag = (c,atk)=>`<span class="tag ${atk?'atk':''}">${c||'normal'}</span>`;
async function tick(){
  try{
    const d = await (await fetch('/data')).json();
    document.getElementById('status').textContent = 'cập nhật mỗi 2s · feed: '+d.feed;
    document.getElementById('t-buckets').textContent = d.summary.buckets;
    document.getElementById('t-alerts').textContent = d.summary.alerts;
    document.getElementById('t-atk').textContent = d.summary.atk_clients;
    document.getElementById('t-upd').textContent = d.summary.last || '—';
    document.getElementById('tile-alerts').classList.toggle('hot', d.summary.alerts>0);
    document.getElementById('tile-atk').classList.toggle('hot', d.summary.atk_clients>0);
    const has = d.buckets.length>0;
    document.getElementById('empty').style.display = has?'none':'block';
    document.getElementById('clients').innerHTML = d.clients.map(c=>`<tr class="${c.alerts>0?'alert':''}">
      <td class="mono">${c.client}</td><td>${clsTag(c.cls,c.alerts>0)}</td>
      <td class="mono">${c.buckets}${c.alerts>0?` · <span style="color:var(--alert)">${c.alerts}⚠</span>`:''}</td>
      <td>${bars(c)}</td></tr>`).join('');
    document.getElementById('buckets').innerHTML = d.buckets.map(r=>`<tr class="${r.alert?'alert':''}">
      <td class="mono">${r.client}</td><td class="mono">${r.wintime}</td>
      <td>${clsTag(r.cls,r.alert)}</td><td>${bars(r)}</td></tr>`).join('');
  }catch(e){ document.getElementById('status').textContent = 'mất kết nối detector…'; }
}
tick(); setInterval(tick, 2000);
</script></body></html>"""


def read_tail(path, maxlines):
    if not os.path.exists(path):
        return []
    with open(path, 'r', errors='replace') as f:
        lines = f.readlines()[-maxlines:]
    out = []
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except Exception:
            pass
    return out


def compute(feed_path):
    rows = read_tail(feed_path, MAX_LINES)
    # Dedupe by (client, win) keeping the PEAK the bucket ever reached this session, not the last tick.
    # The detector re-emits a window every tick; once its L7 requests age out of the sliding view a later
    # re-emit can read p_l7=0, which keep-last would show. Keeping the max (and OR-ing alert) makes the
    # dashboard HOLD the score a bucket hit -- so an L3/4 flood's many later buckets can't bury the L7=1.0
    # the injection phase produced. Reading the whole feed (not a short tail) keeps it from scrolling away.
    peak = {}
    for r in rows:
        k = (r.get('client'), r.get('win'))
        a = peak.get(k)
        if a is None:
            peak[k] = dict(r)
            continue
        a['p_fused'] = max(a.get('p_fused', 0), r.get('p_fused', 0))
        a['p_l34'] = max(a.get('p_l34', 0), r.get('p_l34', 0))
        a['p_l7'] = max(a.get('p_l7', 0), r.get('p_l7', 0))
        a['has_l34'] = max(a.get('has_l34', 0), r.get('has_l34', 0))
        a['has_l7'] = max(a.get('has_l7', 0), r.get('has_l7', 0))
        a['alert'] = max(a.get('alert', 0), r.get('alert', 0))
        a['t'] = r.get('t', a.get('t'))                 # keep the newest timestamp for "last update"
        a['wstart'] = r.get('wstart', a.get('wstart'))
        if r.get('alert') and r.get('cls', 'normal') != 'normal':
            a['cls'] = r.get('cls')
    vals = list(peak.values())
    clients = {}
    for r in vals:
        c = clients.setdefault(r.get('client'), {
            'client': r.get('client'), 'p_fused': 0.0, 'p_l34': 0.0, 'p_l7': 0.0,
            'alerts': 0, 'buckets': 0, 'cls': 'normal'})
        c['p_fused'] = max(c['p_fused'], r.get('p_fused', 0))
        c['p_l34'] = max(c['p_l34'], r.get('p_l34', 0))
        c['p_l7'] = max(c['p_l7'], r.get('p_l7', 0))
        c['buckets'] += 1
        c['alerts'] += int(r.get('alert', 0))
        if r.get('alert') and r.get('cls', 'normal') != 'normal':
            c['cls'] = r.get('cls')
    client_list = sorted(clients.values(), key=lambda c: (c['alerts'] > 0, c['p_fused']), reverse=True)
    recent = sorted(vals, key=lambda r: (r.get('alert', 0), r.get('win', 0)), reverse=True)[:MAX_ROWS]
    for r in recent:
        ws = r.get('wstart', 0)
        r['wintime'] = time.strftime('%H:%M:%S', time.gmtime(ws)) if ws > 1e8 else str(r.get('win', 0))
    last = max((r.get('t', '') for r in vals), default='')
    summary = {
        'buckets': len(vals),
        'alerts': sum(int(r.get('alert', 0)) for r in vals),
        'atk_clients': sum(1 for c in clients.values() if c['alerts'] > 0),
        'last': last.replace('T', ' ').replace('Z', '') if last else '',
    }
    return {'summary': summary, 'clients': client_list, 'buckets': recent, 'feed': os.path.basename(feed_path)}


def make_handler(feed_path):
    class H(BaseHTTPRequestHandler):
        def _send(self, body, ctype):
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.startswith('/data'):
                self._send(json.dumps(compute(feed_path)).encode(), 'application/json')
            else:
                self._send(PAGE.encode(), 'text/html; charset=utf-8')

        def log_message(self, *a):            # keep the console quiet
            pass
    return H


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--feed', default=os.environ.get('FEED', FEED), help='JSONL feed from live_detect_fused.py --feed')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8080)
    a = ap.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(a.feed))
    print(f'live dashboard: http://{a.host}:{a.port}/   (feed: {a.feed})', flush=True)
    print('Ctrl-C to stop.', flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == '__main__':
    main()

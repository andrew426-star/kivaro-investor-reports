"""Local live dashboard for a T4 sim run: one chart per market with the agent's entries and exits, its open
position (entry, stop, target), P&L (the agent's own and T4's), the trade list and the tail of each market's log.

Read-only: it reads the run's files in results/ as they are written and never connects to T4, so it cannot
disturb the agent's session. Serves on http://127.0.0.1:8765 (this PC only).

    python scripts/t4_dashboard.py                 # follows the newest run (newest results/t4_live_health*.json)
    python scripts/t4_dashboard.py --health results/t4_live_health_2026-12-13_ES_NQ_6E_CL_MBT_MET_sw_night_orders.json
"""
from __future__ import annotations

import argparse
import json
import math
import pickle
import re
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RESULTS = REPO / "results"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from run_live_t4 import MARKETS, market_suffix  # noqa: E402  (the runner's own market table)

BAR_RE = re.compile(r"^\[(?P<ts>[^\]]+)\] \[\w+\] bar (?P<hm>\d\d:\d\d)Z .*?pos=(?P<pos>[+-]?\d+)"
                    r"(?: entry=(?P<entry>[\d.]+) stop=(?P<stop>[\w.]+) target=(?P<target>[\w.]+))?"
                    r" trades=(?P<trades>\d+)(?: t4_upl=(?P<upl>-?[\d.]+))?(?: t4_rpl=(?P<rpl>-?[\d.]+))?")
POS_RE = re.compile(r"Position update net=(?P<net>-?\d+) buys=\d+ sells=\d+(?: avg=(?P<avg>[\d.]+))?(?: rpl=(?P<rpl>-?[\d.]+))?")
TS_RE = re.compile(r"^\[(?P<ts>[^\]]+)\] \[(?P<kind>\w+)\]")


def newest_health() -> Path | None:
    files = sorted(RESULTS.glob("t4_live_health*.json"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def run_config(health: Path) -> dict:
    """The run's markets and file templates, taken from the command line the supervisor recorded."""
    h = json.loads(health.read_text(encoding="utf-8"))
    cmd = h.get("cmd") or []
    args = cmd[cmd.index("scripts/run_live_t4.py") + 1:] if "scripts/run_live_t4.py" in cmd else cmd

    def flag(name, default=None):
        return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else default

    markets = [m.strip().upper() for m in (flag("--markets") or flag("--market") or "ES").split(",") if m.strip()]
    return {"markets": markets, "bars": flag("--bars-out"), "actions": flag("--actions-out"),
            "log": flag("--log-out"), "state": flag("--state-file"), "live_orders": "--live-orders" in args}


def path_for(template: str | None, m: str) -> Path | None:
    if not template:
        return None
    p = Path(template.replace("{m}", market_suffix(m)))
    return p if p.is_absolute() else REPO / p


def read_jsonl(p: Path | None) -> list[dict]:
    out = []
    if p is None or not p.exists():
        return out
    with p.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass   # a line still being written
    return out


def tail_lines(p: Path | None, n: int = 4000) -> list[str]:
    if p is None or not p.exists():
        return []
    with p.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 600_000))
        data = f.read().decode("utf-8", errors="replace")
    return data.splitlines()[-n:]


def num(v):
    try:
        x = float(v)
        return None if math.isnan(x) else x
    except (TypeError, ValueError):
        return None


def load_agent(p: Path | None):
    if p is None or not p.exists():
        return None
    try:
        with p.open("rb") as f:
            return pickle.load(f)   # this run's own state file (written atomically by the runner)
    except Exception:
        return None


def market_state(cfg: dict, m: str) -> dict:
    spec = MARKETS.get(m, {})
    pv = float(spec.get("point_value", 1.0))
    bars = {}
    for b in read_jsonl(path_for(cfg["bars"], m)):
        bars[b["t"]] = b
    bars = [bars[k] for k in sorted(bars)][-400:]
    actions = read_jsonl(path_for(cfg["actions"], m))

    st = load_agent(path_for(cfg["state"], m))
    trades, open_trade, pos = [], None, 0
    if st and st.get("agent") is not None:
        ag = st["agent"].state
        pos = int(ag.position)
        for t in ag.trades:
            trades.append({"side": t.side, "contracts": t.contracts, "entry_time": str(t.entry_time),
                           "exit_time": str(t.exit_time), "entry": num(t.fill_entry_price or t.entry_price),
                           "exit": num(t.fill_exit_price or t.exit_price), "pnl": num(t.pnl_gross),
                           "reason": t.exit_reason, "mindset": t.mindset})
        ct = ag.current_trade
        if ct is not None and pos:
            open_trade = {"side": ct.side, "contracts": ct.contracts, "entry_time": str(ct.entry_time),
                          "entry": num(ct.fill_entry_price or ct.entry_price),
                          "stop": None if ag.stop_removed else num(ct.stop_price), "stop_removed": bool(ag.stop_removed),
                          "target": num(ct.target_price)}

    lines = tail_lines(path_for(cfg["log"], m))
    t4 = {"net": None, "avg": None, "upl": None, "rpl": None}
    last_log_ts, errors = None, []
    for ln in lines:
        mt = TS_RE.match(ln)
        if mt:
            last_log_ts = mt.group("ts")
            if mt.group("kind") == "err":
                errors.append(ln)
        mp = POS_RE.search(ln)
        if mp:
            t4["net"] = int(mp.group("net"))
            t4["avg"] = num(mp.group("avg")) if t4["net"] else None
        mb = BAR_RE.match(ln)
        if mb:
            if mb.group("upl") is not None:
                t4["upl"] = num(mb.group("upl"))
            if mb.group("rpl") is not None:
                t4["rpl"] = num(mb.group("rpl"))

    last_close = bars[-1]["c"] if bars else None
    realized = sum(t["pnl"] or 0.0 for t in trades)
    unreal = 0.0
    if open_trade and last_close is not None and open_trade["entry"] is not None:
        unreal = (last_close - open_trade["entry"]) * pos * pv
    contracts = sum(t["contracts"] for t in trades)
    return {"market": m, "point_value": pv, "tick": spec.get("tick_size"), "bars": bars, "actions": actions,
            "trades": trades, "open": open_trade, "pos": pos, "last_close": last_close,
            "realized": realized, "unrealized": unreal, "per_contract": (realized / contracts) if contracts else None,
            "t4": t4, "last_log": last_log_ts, "errors": errors[-5:], "log_tail": lines[-25:],
            "last_bar_t": bars[-1]["t"] if bars else None}


CFG_CACHE: dict[str, dict] = {}


class Handler(BaseHTTPRequestHandler):
    health: Path | None = None

    def log_message(self, *a):
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/state"):
            health = self.health or newest_health()
            if health is None or not health.exists():
                return self._send(200, json.dumps({"error": "No run found (no results/t4_live_health*.json yet)."}).encode(),
                                  "application/json")
            try:
                cfg = run_config(health)
                if cfg["bars"] is None and str(health) in CFG_CACHE:   # an older runner wrote no cmd after an exit
                    cfg = CFG_CACHE[str(health)]
                CFG_CACHE[str(health)] = cfg
                h = json.loads(health.read_text(encoding="utf-8"))
                body = {"run": health.name, "health": {k: h.get(k) for k in ("ts", "status", "attempt")},
                        "live_orders": cfg["live_orders"], "now": time.time(),
                        "markets": [market_state(cfg, m) for m in cfg["markets"]]}
            except Exception as e:   # show the problem on the page rather than a blank screen
                body = {"error": f"{type(e).__name__}: {e}"}
            return self._send(200, json.dumps(body, default=str).encode(), "application/json")
        if self.path in ("/", "/index.html"):
            return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        self._send(404, b"not found", "text/plain")


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>T4 agent dashboard</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--bg:#0f1115;--panel:#171a21;--line:#262b36;--text:#e6e8ee;--muted:#8b93a7;--up:#26a69a;--down:#ef5350;
--entry:#f5c542;--stop:#ef5350;--target:#26a69a;--accent:#6ea8fe}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:13px/1.4 system-ui,Segoe UI,sans-serif}
header{display:flex;gap:16px;align-items:center;padding:10px 16px;border-bottom:1px solid var(--line);flex-wrap:wrap}
header h1{font-size:15px;margin:0}.pill{padding:2px 8px;border-radius:10px;background:var(--line);color:var(--muted)}
.pill.ok{background:#173d2f;color:#7ee2b8}.pill.bad{background:#4a1d1f;color:#ff9a98}.pill.warn{background:#4a3c14;color:#f5d67b}
#totals{display:flex;gap:18px;margin-left:auto}.tot b{font-size:15px}
main{display:grid;grid-template-columns:repeat(auto-fill,minmax(560px,1fr));gap:12px;padding:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px}
.head{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}.head h2{margin:0;font-size:16px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin:8px 0}
.stat{background:#12151b;border-radius:6px;padding:6px}.stat span{display:block;color:var(--muted);font-size:11px}
.stat b{font-size:14px;font-variant-numeric:tabular-nums}
canvas{width:100%;height:260px;display:block;background:#12151b;border-radius:6px}
.pos{color:var(--up)}.neg{color:var(--down)}.muted{color:var(--muted)}
details{margin-top:6px}summary{cursor:pointer;color:var(--muted)}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:12px}
td,th{padding:3px 4px;border-bottom:1px solid var(--line);text-align:right}th{color:var(--muted);font-weight:500}
td:first-child,th:first-child{text-align:left}
pre{margin:0;max-height:220px;overflow:auto;font:11px/1.35 Consolas,monospace;white-space:pre-wrap;color:#c3c8d4}
.err{color:#ff9a98}.legend{color:var(--muted);font-size:11px}.legend i{display:inline-block;width:10px;height:2px;vertical-align:middle;margin:0 3px 0 8px}
#msg{padding:16px;color:var(--muted)}
</style></head><body>
<header><h1>T4 agent dashboard</h1><span id="run" class="pill">loading…</span><span id="conn" class="pill"></span>
<span id="mode" class="pill"></span><div id="totals"></div></header>
<div id="msg"></div><main id="grid"></main>
<script>
const fmt$=v=>v==null?'–':(v<0?'-':'')+'$'+Math.abs(v).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
const cls=v=>v==null?'':(v<0?'neg':(v>0?'pos':''));
const ago=s=>s<90?Math.round(s)+'s':s<5400?Math.round(s/60)+' min':(s/3600).toFixed(1)+' h';
function dec(m){const t=m.tick||0.01;const s=String(t);return s.includes('.')?s.split('.')[1].length:0}
function card(m){
  let el=document.getElementById('c-'+m.market);
  if(!el){el=document.createElement('section');el.className='card';el.id='c-'+m.market;
    el.innerHTML=`<div class="head"><h2>${m.market}</h2><span class="pos-pill pill"></span><span class="age muted"></span></div>
    <div class="stats"></div><canvas></canvas>
    <div class="legend">▲ buy ▼ sell <i style="background:var(--entry)"></i>entry <i style="background:var(--stop)"></i>stop <i style="background:var(--target)"></i>target</div>
    <details class="trades"><summary>Trades</summary><table></table></details>
    <details class="log"><summary>Log</summary><pre></pre></details>`;
    document.getElementById('grid').appendChild(el);}
  return el;
}
function render(d){
  const msg=document.getElementById('msg');
  if(d.error){msg.textContent=d.error;return}msg.textContent='';
  document.getElementById('run').textContent=d.run.replace('t4_live_health_','').replace('.json','');
  const hs=d.health||{};
  const conn=document.getElementById('conn');
  // the supervisor writes 'starting' when it (re)connects, 'exited' while it waits to reconnect, 'done' at the end
  const st={starting:['connected','ok'],exited:['reconnecting','warn'],done:['finished',''],failed:['failed','bad']}[hs.status]||[hs.status||'?','warn'];
  conn.textContent=`runner: ${st[0]}${hs.attempt>1?' · '+(hs.attempt-1)+' reconnects':''}${hs.ts?' · since '+new Date(hs.ts).toLocaleString():''}`;
  conn.className='pill '+st[1];
  const mode=document.getElementById('mode');mode.textContent=d.live_orders?'orders sent to sim':'dry-run (no orders)';
  mode.className='pill '+(d.live_orders?'warn':'');
  let R=0,U=0,T4=0,hasT4=false;
  for(const m of d.markets){
    R+=m.realized;U+=m.unrealized;if(m.t4.upl!=null||m.t4.rpl!=null){hasT4=true;T4+=(m.t4.upl||0)+(m.t4.rpl||0)}
    const el=card(m),D=dec(m);
    const pp=el.querySelector('.pos-pill');pp.textContent=m.pos?(m.pos>0?'LONG ':'SHORT ')+Math.abs(m.pos):'flat';
    pp.className='pos-pill pill '+(m.pos>0?'ok':(m.pos<0?'bad':''));
    const lastAge=m.last_bar_t?(d.now-m.last_bar_t/1000-300):null;
    const a=el.querySelector('.age');a.textContent=m.last_bar_t?`last bar ${ago(Math.max(0,lastAge))} ago`:'no bars yet';
    a.className='age '+(lastAge!=null&&lastAge>900?'err':'muted');
    const t4net=m.t4.net==null?'–':m.t4.net;
    const mismatch=m.t4.net!=null&&d.live_orders&&m.t4.net!==m.pos;
    const o=m.open;
    el.querySelector('.stats').innerHTML=[
      ['Last',m.last_close==null?'–':m.last_close.toFixed(D),''],
      ['Agent P&L (open)',fmt$(m.unrealized),cls(m.unrealized)],
      ['Agent P&L (closed)',fmt$(m.realized),cls(m.realized)],
      ['$/contract (closed)',fmt$(m.per_contract),cls(m.per_contract)],
      ['Entry',o&&o.entry!=null?o.entry.toFixed(D):'–',''],
      ['Stop',o?(o.stop_removed?'removed':(o.stop!=null?o.stop.toFixed(D):'–')):'–',o&&o.stop_removed?'neg':''],
      ['Target',o&&o.target!=null?o.target.toFixed(D):'–',''],
      ['T4 net / P&L',`${t4net}${mismatch?' ≠ agent':''} · ${m.t4.upl==null&&m.t4.rpl==null?'–':fmt$((m.t4.upl||0)+(m.t4.rpl||0))}`,mismatch?'neg':cls((m.t4.upl||0)+(m.t4.rpl||0))],
    ].map(([k,v,c])=>`<div class="stat"><span>${k}</span><b class="${c}">${v}</b></div>`).join('');
    draw(el.querySelector('canvas'),m,D);
    el.querySelector('.trades summary').textContent=`Trades (${m.trades.length})`;
    el.querySelector('.trades table').innerHTML='<tr><th>Exit time (UTC)</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>Reason</th><th>P&L</th></tr>'+
      m.trades.slice().reverse().map(t=>`<tr><td>${(t.exit_time||'').slice(5,16).replace('T',' ')}</td><td>${t.side}</td><td>${t.contracts}</td><td>${t.entry==null?'':t.entry.toFixed(D)}</td><td>${t.exit==null?'':t.exit.toFixed(D)}</td><td>${t.reason||''}</td><td class="${cls(t.pnl)}">${fmt$(t.pnl)}</td></tr>`).join('');
    const pre=el.querySelector('.log pre');const atBottom=pre.scrollTop+pre.clientHeight>=pre.scrollHeight-4;
    pre.innerHTML=m.log_tail.map(l=>{const e=l.replace(/&/g,'&amp;').replace(/</g,'&lt;');return /\[err\]/.test(l)?`<span class="err">${e}</span>`:e}).join('\n');
    if(atBottom)pre.scrollTop=pre.scrollHeight;
  }
  document.getElementById('totals').innerHTML=
    `<span class="tot">Agent open <b class="${cls(U)}">${fmt$(U)}</b></span><span class="tot">Agent closed <b class="${cls(R)}">${fmt$(R)}</b></span>`+
    (hasT4?`<span class="tot">T4 total <b class="${cls(T4)}">${fmt$(T4)}</b></span>`:'')+
    `<span class="tot muted">updated ${new Date().toLocaleTimeString()}</span>`;
}
function draw(cv,m,D){
  const dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;cv.width=W*dpr;cv.height=H*dpr;
  const g=cv.getContext('2d');g.scale(dpr,dpr);g.clearRect(0,0,W,H);
  const bars=m.bars.slice(-120);if(!bars.length){g.fillStyle='#8b93a7';g.fillText('Waiting for the first 5-minute bar…',12,20);return}
  const o=m.open;let lo=Math.min(...bars.map(b=>b.l)),hi=Math.max(...bars.map(b=>b.h));
  if(o){for(const v of [o.entry,o.stop,o.target])if(v!=null){lo=Math.min(lo,v);hi=Math.max(hi,v)}}
  const pad=(hi-lo)*0.06||1;lo-=pad*2.5;hi+=pad*2.5;const L=8,R=64,T=8,B=18,cw=(W-L-R)/bars.length;
  const y=v=>T+(hi-v)/(hi-lo)*(H-T-B);
  g.strokeStyle='#262b36';g.fillStyle='#8b93a7';g.font='10px system-ui';g.lineWidth=1;
  for(let i=0;i<=4;i++){const v=lo+(hi-lo)*i/4;g.beginPath();g.moveTo(L,y(v));g.lineTo(W-R,y(v));g.stroke();g.fillText(v.toFixed(D),W-R+4,y(v)+3)}
  const idx={};bars.forEach((b,i)=>{idx[b.t]=i;const x=L+i*cw+cw/2,up=b.c>=b.o;g.strokeStyle=g.fillStyle=up?'#26a69a':'#ef5350';
    g.beginPath();g.moveTo(x,y(b.h));g.lineTo(x,y(b.l));g.stroke();const bw=Math.max(1,cw*0.6);
    g.fillRect(x-bw/2,Math.min(y(b.o),y(b.c)),bw,Math.max(1,Math.abs(y(b.o)-y(b.c))));
    if(i%24===0){const dt=new Date(b.t);g.fillStyle='#8b93a7';g.fillText(dt.toISOString().slice(11,16)+'Z',x-12,H-4)}});
  const line=(v,c,lab)=>{if(v==null)return;g.strokeStyle=c;g.setLineDash([4,3]);g.beginPath();g.moveTo(L,y(v));g.lineTo(W-R,y(v));g.stroke();g.setLineDash([]);
    g.fillStyle=c;g.fillText(lab,W-R+4,y(v)-3)};
  if(o){line(o.entry,'#f5c542','entry');if(!o.stop_removed)line(o.stop,'#ef5350','stop');line(o.target,'#26a69a','target')}
  // agent actions: the action is decided on a bar's close; the bar it closed is 5 min before the action time
  for(const a of m.actions){const t=Date.parse(a.time)-0;let i=idx[t];if(i==null)i=idx[t-300000];if(i==null)continue;
    // entries/flips carry a side: a long is a green arrow under the bar, a short a red arrow over it; exits are a
    // white dot at the closing price. Each is labelled with the agent's action.
    const x=L+i*cw+cw/2,b=bars[i],act=a.action||{},name=(act.action||'').replace('_ENTRY','').replace('_',' '),side=act.side||'';
    g.lineWidth=1.5;g.strokeStyle='#0f1115';g.font='bold 10px system-ui';
    if(side==='LONG'){const yy=y(b.l)+4;g.fillStyle='#3ddc97';g.beginPath();g.moveTo(x,yy);g.lineTo(x-7,yy+11);g.lineTo(x+7,yy+11);g.closePath();g.stroke();g.fill();
      g.fillText(name,x-g.measureText(name).width/2,yy+22)}
    else if(side==='SHORT'){const yy=y(b.h)-4;g.fillStyle='#ff6b6b';g.beginPath();g.moveTo(x,yy);g.lineTo(x-7,yy-11);g.lineTo(x+7,yy-11);g.closePath();g.stroke();g.fill();
      g.fillText(name,x-g.measureText(name).width/2,yy-15)}
    else{const yy=y(a.bar_close);g.fillStyle='#ffffff';g.beginPath();g.arc(x,yy,5,0,7);g.stroke();g.fill();
      g.fillText(name+(act.reason?' '+act.reason:''),x+8,yy+3)}
    g.lineWidth=1}
}
async function tick(){try{const r=await fetch('/api/state',{cache:'no-store'});render(await r.json())}
  catch(e){document.getElementById('msg').textContent='Dashboard server not reachable: '+e}}
tick();setInterval(tick,5000);window.addEventListener('resize',tick);
</script></body></html>
"""


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--health", help="Health file of the run to show (default: the newest results/t4_live_health*.json)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true", help="Don't open the page in the default browser")
    a = p.parse_args()
    if a.health:
        Handler.health = Path(a.health) if Path(a.health).is_absolute() else REPO / a.health
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    url = f"http://127.0.0.1:{a.port}/"
    print(f"T4 dashboard on {url} (read-only; Ctrl+C to stop)", flush=True)
    if not a.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

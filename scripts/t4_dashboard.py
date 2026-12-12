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
import socket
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


_STATE_CACHE: dict[str, tuple] = {}


def load_agent(p: Path | None):
    """The runner's saved state. Re-read only when the file changed (the runner saves once per bar), so the dashboard
    almost never has the file open when the runner replaces it."""
    if p is None:
        return None
    try:
        sig = (p.stat().st_mtime_ns, p.stat().st_size)
    except OSError:
        return None
    hit = _STATE_CACHE.get(str(p))
    if hit and hit[0] == sig:
        return hit[1]
    st = _read_state(p)
    if st is not None:
        _STATE_CACHE[str(p)] = (sig, st)
    return st if st is not None else (hit[1] if hit else None)


def _read_state(p: Path):
    # Hold the file open as briefly as possible: on Windows the runner cannot replace it while it is open here
    # (the runner retries, but the shorter the better). Read the bytes, close, then unpickle.
    try:
        with p.open("rb") as f:
            data = f.read()
        return pickle.loads(data)   # this run's own state file (written atomically by the runner)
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
    contract = (st or {}).get("market_id")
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
    return {"market": m, "contract": contract, "name": spec.get("name", m), "point_value": pv, "tick": spec.get("tick_size"), "bars": bars, "actions": actions,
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
/* Laid out like the T4 sim workspace: account bar, contract ladder, chart, accounts, order book, contract history,
   quote board. Picking a market on the quote board (or a tab) links the ladder, chart and history to it. */
:root{--bg:#000;--win:#0a0a0a;--bar:#2b2b2b;--bar2:#1c1c1c;--line:#3a3a3a;--text:#dcdcdc;--muted:#9a9a9a;
--grp:#5a5a5a;--olive:#6b6b2a;--green:#3f6b2a;--blue:#2a4f7a;--red:#8a2a2a;--up:#2ecc71;--down:#ff4d4d;--sel:#3d5a80}
*{box-sizing:border-box}html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--text);font:12px/1.3 Segoe UI,Tahoma,sans-serif;overflow:hidden}
#ws{display:grid;height:100vh;gap:3px;padding:3px;
 grid-template-columns:300px 1fr 1fr 0.9fr;grid-template-rows:auto 1fr 0.55fr 0.85fr;
 grid-template-areas:"acct acct acct acct" "ladder chart chart accounts" "ladder book book history" "quote quote quote history"}
.win{background:var(--win);border:1px solid var(--line);display:flex;flex-direction:column;min-width:0;min-height:0}
.win.max{position:fixed;inset:3px;z-index:10}
.tb{background:var(--bar);display:flex;align-items:center;gap:6px;padding:2px 6px;height:20px;flex:none;font-size:11px}
.tb .ico{width:12px;height:12px;border-radius:50%;flex:none}.tb .t{flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tb button{background:none;border:0;color:var(--muted);cursor:pointer;font-size:12px;padding:0 3px}.tb button:hover{color:#fff}
.tools{background:var(--bar2);display:flex;gap:2px;padding:2px 4px;flex:none;flex-wrap:wrap;align-items:center}
.tab{padding:2px 9px;background:#2f2f2f;color:#cfcfcf;cursor:pointer;border:1px solid #444;font-size:11px}
.tab.on{background:#5a5a5a;color:#fff}.body{flex:1;overflow:auto;min-height:0;position:relative}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th{background:#262626;color:#cfcfcf;font-weight:400;text-align:left;padding:2px 5px;border-right:1px solid #3a3a3a;position:sticky;top:0;white-space:nowrap}
td{padding:1px 5px;border-bottom:1px solid #1d1d1d;white-space:nowrap}td.n{text-align:right}
tr.grp td{background:var(--grp);color:#fff;font-weight:600}tr.row{cursor:pointer}tr.row:hover td{background:#1a1a1a}
tr.row.sel td{background:#22324a}
.c-olive{background:var(--olive)!important}.c-green{background:var(--green)!important}.c-blue{background:var(--blue)!important}.c-red{background:var(--red)!important}
.up{color:var(--up)}.down{color:var(--down)}.muted{color:var(--muted)}.err{color:#ff7b7b}
#acct{grid-area:acct;flex-direction:row;align-items:center;gap:16px;padding:4px 10px;background:#111}
#acct .logo{background:#0b2a6b;color:#fff;font-weight:700;padding:4px 10px;letter-spacing:1px}
#acct .k{color:var(--muted)}#acct .v{font-weight:600;font-size:13px;margin-left:6px}
.pill{padding:1px 8px;border-radius:2px;background:#333}.pill.ok{background:#1f5130}.pill.warn{background:#6b5313}.pill.bad{background:#6b1f1f}
#ladder{grid-area:ladder}#chart{grid-area:chart}#accounts{grid-area:accounts}#book{grid-area:book}#history{grid-area:history}#quote{grid-area:quote}
.lad td{text-align:center;padding:0 4px;height:17px}.lad td.px{background:#141414;color:#ddd;width:34%}
.lad tr.last td.px{background:#c9c9c9;color:#000;font-weight:700}.lad tr.entry td.px{background:#7a6510;color:#fff}
.lad tr.stop td.px{background:var(--red);color:#fff}.lad tr.target td.px{background:var(--green);color:#fff}
.lad td.tag{color:var(--muted);font-size:10px;width:33%}
.netbox{display:grid;grid-template-columns:auto 1fr;gap:2px 8px;padding:4px 8px;background:#111;flex:none}
canvas{width:100%;height:100%;display:block}
pre{margin:0;padding:4px;font:11px/1.35 Consolas,monospace;white-space:pre-wrap;color:#c8c8c8}
#msg{position:fixed;bottom:6px;right:8px;color:#ffb3b3;z-index:20}
</style></head><body>
<div id="ws">
 <div id="acct" class="win"><span class="logo">T4 AGENT</span><span id="runname" class="muted"></span>
  <span><span class="k">Runner</span> <span id="conn" class="pill">…</span></span><span id="mode" class="pill"></span>
  <span><span class="k">Agent P&amp;L</span><span id="aPL" class="v">–</span></span>
  <span title="Open trades valued at the last 5-minute bar close"><span class="k">Open</span><span id="aU" class="v">–</span></span><span><span class="k">Closed</span><span id="aR" class="v">–</span></span>
  <span><span class="k">T4 P&amp;L</span><span id="tPL" class="v">–</span></span><span id="upd" class="muted" style="margin-left:auto"></span></div>

 <div id="ladder" class="win"><div class="tb"><span class="ico" style="background:#3a7bd5"></span><span class="t" id="ladT">Contract</span><button data-max>▢</button></div>
  <div class="tools" id="ladTabs"></div>
  <div class="netbox"><span class="muted">Net</span><b id="ladNet">0</b><span class="muted">T4 net</span><b id="ladT4">–</b><span class="muted">UP&amp;L</span><b id="ladU">–</b><span></span><span id="ladStep" class="muted"></span></div>
  <div class="body" id="ladBody"><table class="lad"><tbody></tbody></table></div></div>

 <div id="chart" class="win"><div class="tb"><span class="ico" style="background:#5aa0e0"></span><span class="t" id="chT">Chart</span><button data-max>▢</button></div>
  <div class="tools" id="chTabs"></div><div class="body"><canvas id="cv"></canvas></div></div>

 <div id="accounts" class="win"><div class="tb"><span class="ico" style="background:#e0b040"></span><span class="t">All - Accounts</span><button data-max>▢</button></div>
  <div class="body"><table><thead><tr><th>Account</th><th>Runner</th><th>Open Positions</th><th>Agent Open</th><th>Agent Closed</th><th>Agent Total</th><th>T4 Total P&amp;L</th><th>Closed Trades</th><th title="Closed trades' gross P&amp;L per contract">$/Contract</th></tr></thead><tbody id="acctRows"></tbody></table></div></div>

 <div id="book" class="win"><div class="tb"><span class="ico" style="background:#d04040"></span><span class="t">All - Order Book</span><button data-max>▢</button></div>
  <div class="tools" id="bookTabs"></div>
  <div class="body"><table><thead><tr><th>Time</th><th>Market</th><th>Buy/Sell</th><th>Volume</th><th>Order Type</th><th>Agent Action</th><th title="Close of the bar the agent decided on; the fill price is T4's">Bar Close</th><th>Status</th></tr></thead><tbody id="bookRows"></tbody></table></div></div>

 <div id="history" class="win"><div class="tb"><span class="ico" style="background:#e0c040"></span><span class="t" id="hisT">Contract History</span><button data-max>▢</button></div>
  <div class="tools" id="hisTabs"></div>
  <div class="body" id="hisBody"></div></div>

 <div id="quote" class="win"><div class="tb"><span class="ico" style="background:#40c060"></span><span class="t">Quote Board</span><button data-max>▢</button></div>
  <div class="body"><table><thead><tr><th>Contract</th><th>Market</th><th title="Whether 5-minute bars are arriving (Stale: none for 15 min)">Feed</th><th title="Change since the first bar of this session">Session Chg %</th><th title="Change since the first bar of this session">Session Chg</th><th title="Close of the last completed 5-minute bar">Last Bar Close</th><th>Session High</th><th>Session Low</th><th title="Sum of the 5-minute bars' volume this session">Volume</th><th title="The agent's position">Agent Net</th><th title="T4's position in the account">T4 Net</th><th>Entry</th><th>Stop</th><th>Target</th><th title="Open P&amp;L at the last bar close plus closed trades, gross">Agent P&amp;L</th><th title="T4's own unrealized + realized P&amp;L for this market">T4 P&amp;L</th></tr></thead><tbody id="quoteRows"></tbody></table></div></div>
</div><div id="msg"></div>
<script>
const NAMES={ES:'E-mini S&P 500',NQ:'E-mini NASDAQ-100','6E':'Euro FX',CL:'Crude Oil',MBT:'Micro Bitcoin',MET:'Micro Ether'};
const GROUP={ES:'Equities',NQ:'Equities','6E':'Currencies',CL:'Energies',MBT:'Crypto',MET:'Crypto'};
const fmt$=v=>v==null?'–':(v<0?'-':'')+'$'+Math.abs(v).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
const cls=v=>v==null||v===0?'':(v<0?'down':'up');
const dec=m=>{const s=String(m.tick||0.01);return s.includes('.')?s.split('.')[1].length:0};
const fx=(v,D)=>v==null?'–':Number(v).toFixed(D);
const esc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;');
const hm=t=>{const d=new Date(t);return d.toLocaleString(undefined,{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'})};
let D=null,sel=localStorage.getItem('t4dash.sel')||null,bookTab='All',hisTab='Actions';
function pick(m){sel=m;localStorage.setItem('t4dash.sel',m);render()}
function tabs(el,items,cur,on){el.innerHTML='';for(const it of items){const b=document.createElement('span');b.className='tab'+(it===cur?' on':'');b.textContent=it;b.onclick=()=>on(it);el.appendChild(b)}}
document.querySelectorAll('[data-max]').forEach(b=>b.onclick=()=>{b.closest('.win').classList.toggle('max');render()});
function session(m){ // bars of the latest trading session (since the last gap over an hour)
  const b=m.bars;let i=b.length-1;while(i>0&&b[i].t-b[i-1].t<=3600000)i--;return b.slice(i)}
function render(){
  const d=D;if(!d)return;const msg=document.getElementById('msg');
  if(d.error){msg.textContent=d.error;return}msg.textContent='';
  const ms=d.markets||[];if(!sel||!ms.find(m=>m.market===sel))sel=ms[0]&&ms[0].market;
  const m=ms.find(x=>x.market===sel);
  // account bar
  const hs=d.health||{};
  // The supervisor writes 'starting' per attempt, 'exited' while it waits to reconnect, 'done'/'failed' at the end.
  // It cannot say whether the runner is still alive (a killed window leaves 'starting'), so use the newest log line:
  // the runner logs every bar and a STATUS line every 15 min.
  const lastLog=Math.max(0,...ms.map(x=>x.last_log?Date.parse(x.last_log)/1000:0)),quiet=lastLog?d.now-lastLog:null;
  const ago=s=>s<120?Math.round(s)+' s':s<7200?Math.round(s/60)+' min':(s/3600).toFixed(1)+' h';
  let st={starting:['running','ok'],exited:['reconnecting','warn'],done:['finished',''],failed:['failed','bad']}[hs.status]||[hs.status||'?','warn'];
  if((hs.status==='starting'||hs.status==='exited')&&(quiet==null||quiet>17*60))st=['no activity for '+(quiet==null?'?':ago(quiet)),'bad'];
  const conn=document.getElementById('conn');conn.textContent=st[0]+(hs.attempt>1?` · ${hs.attempt-1} reconnects`:'');conn.title='Supervisor status: '+(hs.status||'?')+(hs.ts?' at '+new Date(hs.ts).toLocaleString():'')+(quiet!=null?' · last log line '+ago(quiet)+' ago':'');conn.className='pill '+st[1];
  document.getElementById('runname').textContent=d.run.replace('t4_live_health_','').replace('.json','');
  const mode=document.getElementById('mode');mode.textContent=d.live_orders?'Orders → SIM':'Dry run';mode.className='pill '+(d.live_orders?'warn':'');
  let U=0,R=0,T=0,hasT=false;for(const x of ms){U+=x.unrealized;R+=x.realized;if(x.t4.upl!=null||x.t4.rpl!=null){hasT=true;T+=(x.t4.upl||0)+(x.t4.rpl||0)}}
  const setv=(id,v)=>{const e=document.getElementById(id);e.textContent=fmt$(v);e.className='v '+cls(v)};
  setv('aPL',U+R);setv('aU',U);setv('aR',R);setv('tPL',hasT?T:null);
  document.getElementById('upd').textContent='updated '+new Date().toLocaleTimeString();
  // quote board, grouped like T4's sector tabs
  let q='',last='';for(const x of ms){const g=GROUP[x.market]||'Other';if(g!==last){q+=`<tr class="grp"><td colspan="16">⊟ ${g}</td></tr>`;last=g}
    const Dx=dec(x),sb=session(x),o0=sb.length?sb[0].o:null,chg=(x.last_close!=null&&o0!=null)?x.last_close-o0:null;
    const hi=sb.length?Math.max(...sb.map(b=>b.h)):null,lo=sb.length?Math.min(...sb.map(b=>b.l)):null,vol=sb.reduce((a,b)=>a+(b.v||0),0);
    const age=x.last_bar_t?(d.now-x.last_bar_t/1000-300):null;const mode=x.last_bar_t==null?'No data':(age>900?'Stale':'Live');
    const t4p=(x.t4.upl==null&&x.t4.rpl==null)?null:(x.t4.upl||0)+(x.t4.rpl||0),o=x.open;
    const mism=x.t4.net!=null&&d.live_orders&&x.t4.net!==x.pos;
    q+=`<tr class="row${x.market===sel?' sel':''}" data-m="${x.market}"><td>${esc(NAMES[x.market]||x.market)}</td><td>${esc((x.contract||x.market).replace(/^X\S+\s/,''))}</td>
    <td class="${mode==='Live'?'up':'down'}">${mode}</td><td class="n ${cls(chg)}">${chg==null||!o0?'':(chg/o0*100).toFixed(2)+'%'}</td><td class="n ${cls(chg)}">${fx(chg,Dx)}</td>
    <td class="n c-green">${fx(x.last_close,Dx)}</td><td class="n">${fx(hi,Dx)}</td><td class="n">${fx(lo,Dx)}</td><td class="n c-olive">${vol?Math.round(vol).toLocaleString():''}</td>
    <td class="n ${x.pos>0?'c-blue':(x.pos<0?'c-red':'')}">${x.pos}</td><td class="n ${mism?'down':''}">${x.t4.net==null?'–':x.t4.net}${mism?' ≠':''}</td>
    <td class="n">${o?fx(o.entry,Dx):''}</td><td class="n ${o&&o.stop_removed?'down':''}">${o?(o.stop_removed?'removed':fx(o.stop,Dx)):''}</td><td class="n">${o?fx(o.target,Dx):''}</td>
    <td class="n ${cls(x.unrealized+x.realized)}">${fmt$(x.unrealized+x.realized)}</td><td class="n ${cls(t4p)}">${fmt$(t4p)}</td></tr>`}
  const qr=document.getElementById('quoteRows');qr.innerHTML=q;qr.querySelectorAll('tr.row').forEach(r=>r.onclick=()=>pick(r.dataset.m));
  // accounts (one row: the agent's sim account)
  const trades=ms.flatMap(x=>x.trades),ncon=trades.reduce((a,t)=>a+t.contracts,0),npos=ms.filter(x=>x.pos).length;
  document.getElementById('acctRows').innerHTML=`<tr class="row sel"><td>SIM agent</td><td class="${st[1]==='ok'?'up':(st[1]==='bad'?'down':'')}">${st[0]}</td><td class="n">${npos}</td>
   <td class="n ${cls(U)}">${fmt$(U)}</td><td class="n ${cls(R)}">${fmt$(R)}</td><td class="n ${cls(U+R)}">${fmt$(U+R)}</td><td class="n ${cls(T)}">${hasT?fmt$(T):'–'}</td>
   <td class="n">${trades.length}</td><td class="n ${cls(R)}">${ncon?fmt$(R/ncon):'–'}</td></tr>`;
  // order book: every agent decision that changed the position, newest first
  tabs(document.getElementById('bookTabs'),['All','Sent','Not sent'],bookTab,t=>{bookTab=t;render()});
  // Each action record carries the agent's position after it (net_pos_state); the change is the order.
  // Records without it (routing halted, orphan position) are events, not agent orders.
  let orders=[];for(const x of ms){let prev=0;for(const a of x.actions){const A=a.action||{},name=A.action||'';
    if(name==='ROUTING_HALTED'){orders.push({t:a.time,m:x.market,ev:true,act:'ORDER ROUTING HALTED: '+(a.reason||''),st:'Not sent',cls:'down'});continue}
    if(name==='ORPHAN_POSITION'){if(a.t4_net){orders.push({t:a.time,m:x.market,side:a.t4_net>0?'Sell':'Buy',vol:Math.abs(a.t4_net),act:'Flatten position the agent did not hold',px:a.approx_price,D:dec(x),st:a.flattened&&d.live_orders?'Sent':'Not sent'})}continue}
    if(a.net_pos_state==null)continue;const dq=a.net_pos_state-prev;prev=a.net_pos_state;if(!dq)continue;
    // routed: the runner sent it. Forced closes book the agent out without an order of their own:
    // FORCED_EOD at the end of a run (the runner then flattens T4 itself), FORCED_SYNC when T4 was already flat.
    let stt=a.routed?'Sent':(!d.live_orders?'Dry run':(a.forced==='post'?'Sent (end-of-run flatten)':(a.forced==='pre'?'Not needed (T4 already flat)':'Not sent')));
    orders.push({t:a.time,m:x.market,side:dq>0?'Buy':'Sell',vol:Math.abs(dq),act:name+(A.reason?' '+A.reason:''),px:a.bar_close,D:dec(x),st:stt})}}
  orders=orders.filter(o=>bookTab==='All'||o.st.startsWith(bookTab)||(bookTab==='Not sent'&&(o.st==='Dry run'||o.st.startsWith('Not')))).sort((a,b)=>b.t.localeCompare(a.t));
  document.getElementById('bookRows').innerHTML=orders.map(o=>o.ev?`<tr><td>${hm(o.t)}</td><td>${esc(NAMES[o.m]||o.m)}</td><td colspan="6" class="down">${esc(o.act)}</td></tr>`:
    `<tr><td>${hm(o.t)}</td><td>${esc(NAMES[o.m]||o.m)}</td><td class="${o.side==='Buy'?'up':'down'}">${o.side}</td><td class="n">${o.vol}</td><td>Market</td><td>${esc(o.act)}</td><td class="n">${fx(o.px,o.D)}</td><td>${esc(o.st)}</td></tr>`).join('')
    ||'<tr><td colspan="8" class="muted">No orders yet</td></tr>';
  if(!m)return;const Dm=dec(m);
  // linked market tabs
  for(const id of ['ladTabs','chTabs','hisTabs'])tabs(document.getElementById(id),ms.map(x=>x.market),sel,pick);
  document.getElementById('ladT').textContent=`${NAMES[m.market]||m.market}${m.contract?' - '+m.contract.replace(/^X\S+\s/,''):''} - Contract`;
  document.getElementById('chT').textContent=`${NAMES[m.market]||m.market} (5 Minute OHLC) - Chart`;
  document.getElementById('hisT').textContent=`${NAMES[m.market]||m.market} - Contract History`;
  // ladder: price ticks around the last price with the agent's entry, stop and target marked
  const ln=document.getElementById('ladNet');ln.textContent=m.pos;ln.className=m.pos>0?'up':(m.pos<0?'down':'');
  document.getElementById('ladT4').textContent=m.t4.net==null?'–':m.t4.net;
  const lu=document.getElementById('ladU');lu.textContent=fmt$(m.unrealized);lu.className=cls(m.unrealized);
  ladder(m,Dm);
  // contract history: the agent's actions, or its closed trades, or the market's log
  const hb=document.getElementById('hisBody');
  const sub=document.getElementById('hisTabs');const ht=document.createElement('span');ht.style.marginLeft='auto';sub.appendChild(ht);
  tabs(ht,['Actions','Trades','Log'],hisTab,t=>{hisTab=t;render()});
  if(hisTab==='Actions')hb.innerHTML='<table><thead><tr><th>Time</th><th>Action</th><th>Side</th><th>Price</th><th>Pos</th></tr></thead><tbody>'+
    m.actions.slice().reverse().map(a=>`<tr><td>${hm(a.time)}</td><td>${esc((a.action||{}).action||'')}${(a.action||{}).reason?' '+esc(a.action.reason):''}</td><td class="${(a.action||{}).side==='LONG'?'up':((a.action||{}).side==='SHORT'?'down':'')}">${esc((a.action||{}).side||'')}</td><td class="n">${fx(a.bar_close??a.approx_price,Dm)}</td><td class="n">${a.net_pos_state??''}</td></tr>`).join('')+'</tbody></table>';
  else if(hisTab==='Trades')hb.innerHTML='<table><thead><tr><th>Exit</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>Reason</th><th>P&amp;L</th></tr></thead><tbody>'+
    m.trades.slice().reverse().map(t=>`<tr><td>${(t.exit_time||'').slice(5,16)}</td><td>${t.side}</td><td class="n">${t.contracts}</td><td class="n">${fx(t.entry,Dm)}</td><td class="n">${fx(t.exit,Dm)}</td><td>${esc(t.reason||'')}</td><td class="n ${cls(t.pnl)}">${fmt$(t.pnl)}</td></tr>`).join('')+'</tbody></table>';
  else{hb.innerHTML='<pre>'+m.log_tail.map(l=>/\[err\]/.test(l)?`<span class="err">${esc(l)}</span>`:esc(l)).join('\n')+'</pre>';hb.scrollTop=hb.scrollHeight}
  draw(document.getElementById('cv'),m,Dm);
}
function ladder(m,Dm){
  // A price ladder like T4's: tick rows around the last price. When the entry/stop/target are too far away to fit,
  // rows skip ticks ("rows every N ticks"). The marked prices are always their own rows at their exact prices.
  const tb=document.querySelector('#ladBody tbody'),body=document.getElementById('ladBody');
  if(m.last_close==null){tb.innerHTML='<tr><td class="muted">No price yet</td></tr>';document.getElementById('ladStep').textContent='';return}
  const tick=m.tick||0.25,o=m.open,rows=Math.max(11,Math.floor(body.clientHeight/18)-1);
  const marks=[{p:m.last_close,c:'last',tag:'LAST'}];
  if(o){if(o.entry!=null)marks.push({p:o.entry,c:'entry',tag:'ENTRY'});
    if(o.stop!=null&&!o.stop_removed)marks.push({p:o.stop,c:'stop',tag:'STOP'});
    if(o.target!=null)marks.push({p:o.target,c:'target',tag:'TARGET'})}
  const L=Math.round(m.last_close/tick),far=Math.max(...marks.map(x=>Math.abs(x.p/tick-L)));
  const half=Math.floor((rows-marks.length)/2),step=Math.max(1,Math.ceil(far/Math.max(1,half)));
  let grid=[];for(let i=-half;i<=half;i++)grid.push({p:(L+i*step)*tick,c:'',tag:''});
  // drop grid rows that would sit on (or within half a row of) a marked price, then merge
  grid=grid.filter(g=>!marks.some(x=>Math.abs(x.p-g.p)<step*tick/2));
  const all=grid.concat(marks).sort((a,b)=>b.p-a.p||(a.c==='last'?1:-1));
  tb.innerHTML=all.map(r=>`<tr class="${r.c}"><td class="tag">${r.c==='entry'?(m.pos>0?'LONG '+m.pos:'SHORT '+(-m.pos)):''}</td><td class="px">${r.p.toFixed(Dm)}</td><td class="tag">${r.tag}</td></tr>`).join('');
  document.getElementById('ladStep').textContent=step>1?`rows every ${step} ticks`:''}
function draw(cv,m,Dm){
  const dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;cv.width=W*dpr;cv.height=H*dpr;
  const g=cv.getContext('2d');g.scale(dpr,dpr);g.fillStyle='#000';g.fillRect(0,0,W,H);
  const all=m.bars,bars=all.slice(-Math.max(40,Math.floor((W-70)/7)));
  if(!bars.length){g.fillStyle='#9a9a9a';g.fillText('Waiting for the first 5-minute bar…',12,20);return}
  const o=m.open;let lo=Math.min(...bars.map(b=>b.l)),hi=Math.max(...bars.map(b=>b.h));
  if(o){for(const v of [o.entry,o.stop,o.target])if(v!=null){lo=Math.min(lo,v);hi=Math.max(hi,v)}}
  const pad=(hi-lo)*0.08||1;lo-=pad*2;hi+=pad*2;const L=6,R=70,T=8,B=18,cw=(W-L-R)/bars.length;
  const y=v=>T+(hi-v)/(hi-lo)*(H-T-B);
  g.font='10px Segoe UI';g.strokeStyle='#262626';g.lineWidth=1;
  for(let i=0;i<=5;i++){const v=lo+(hi-lo)*i/5;g.beginPath();g.moveTo(L,y(v));g.lineTo(W-R,y(v));g.stroke();g.fillStyle='#bdbdbd';g.fillText(v.toFixed(Dm),W-R+6,y(v)+3)}
  // 20-bar average and Bollinger bands, as on the T4 chart
  const off=all.length-bars.length,ma=[],up=[],dn=[];
  for(let i=0;i<bars.length;i++){const j=off+i;if(j<19){ma.push(null);up.push(null);dn.push(null);continue}
    const w=all.slice(j-19,j+1).map(b=>b.c),mu=w.reduce((a,b)=>a+b,0)/20,sd=Math.sqrt(w.reduce((a,b)=>a+(b-mu)**2,0)/20);ma.push(mu);up.push(mu+2*sd);dn.push(mu-2*sd)}
  const path=(arr,c)=>{g.strokeStyle=c;g.beginPath();let st=false;arr.forEach((v,i)=>{if(v==null)return;const x=L+i*cw+cw/2;st?g.lineTo(x,y(v)):g.moveTo(x,y(v));st=true});g.stroke()};
  path(up,'#1f9a3a');path(dn,'#1f9a3a');path(ma,'#2f5fff');
  const idx={};bars.forEach((b,i)=>{idx[b.t]=i;const x=L+i*cw+cw/2,upb=b.c>=b.o;g.strokeStyle=g.fillStyle=upb?'#2ecc71':'#ff3b3b';
    g.beginPath();g.moveTo(x,y(b.h));g.lineTo(x,y(b.l));g.stroke();const bw=Math.max(1,cw*0.6);
    g.fillRect(x-bw/2,Math.min(y(b.o),y(b.c)),bw,Math.max(1,Math.abs(y(b.o)-y(b.c))));
    if(i%Math.max(1,Math.round(60/cw))===0){g.fillStyle='#bdbdbd';g.fillText(new Date(b.t).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}),x-14,H-4)}});
  const line=(v,c,lab)=>{if(v==null)return;g.strokeStyle=c;g.setLineDash([5,3]);g.beginPath();g.moveTo(L,y(v));g.lineTo(W-R,y(v));g.stroke();g.setLineDash([]);
    g.fillStyle=c;g.fillRect(W-R+2,y(v)-7,R-4,14);g.fillStyle='#000';g.fillText(lab+' '+v.toFixed(Dm),W-R+5,y(v)+3)};
  if(o){line(o.entry,'#f5c542','E');if(!o.stop_removed)line(o.stop,'#ff4d4d','S');line(o.target,'#2ecc71','T')}
  const lc=m.last_close;g.fillStyle='#c9c9c9';g.fillRect(W-R+2,y(lc)-7,R-4,14);g.fillStyle='#000';g.fillText(lc.toFixed(Dm),W-R+5,y(lc)+3);
  // The agent's actions: ▲ long entry under the bar, ▼ short entry over it, ● exit at its price, ◆ (orange) a stop
  // dragged or removed, a red line where order routing halted. Each is labelled.
  g.font='bold 10px Segoe UI';
  for(const a of m.actions){const t=Date.parse(a.time),tb=t-(t%300000);let i=idx[t];if(i==null)i=idx[tb];if(i==null)continue;
    const x=L+i*cw+cw/2,b=bars[i],act=a.action||{},nm=act.action||'',side=act.side||'';
    const name=nm.replace('_ENTRY','').replace(/_/g,' ');g.lineWidth=1.5;g.strokeStyle='#000';
    if(nm==='ROUTING_HALTED'){g.strokeStyle='#ff4d4d';g.setLineDash([2,2]);g.beginPath();g.moveTo(x,T);g.lineTo(x,H-B);g.stroke();g.setLineDash([]);
      g.fillStyle='#ff4d4d';g.fillText('ROUTING HALTED',x+4,T+10)}
    else if(side==='LONG'){const yy=y(b.l)+4;g.fillStyle='#3ddc97';g.beginPath();g.moveTo(x,yy);g.lineTo(x-7,yy+11);g.lineTo(x+7,yy+11);g.closePath();g.stroke();g.fill();g.fillText(name,x-g.measureText(name).width/2,yy+22)}
    else if(side==='SHORT'){const yy=y(b.h)-4;g.fillStyle='#ff6b6b';g.beginPath();g.moveTo(x,yy);g.lineTo(x-7,yy-11);g.lineTo(x+7,yy-11);g.closePath();g.stroke();g.fill();g.fillText(name,x-g.measureText(name).width/2,yy-15)}
    else if(nm==='EXIT'&&a.bar_close!=null){const yy=y(a.bar_close);g.fillStyle='#fff';g.beginPath();g.arc(x,yy,5,0,7);g.stroke();g.fill();g.fillText(name+(act.reason?' '+act.reason:''),x+8,yy+3)}
    else if((nm==='REMOVE_STOP'||nm==='DRAG_STOP')&&a.bar_close!=null){const yy=y(a.bar_close);g.fillStyle='#ffa94d';g.beginPath();g.moveTo(x,yy-5);g.lineTo(x+5,yy);g.lineTo(x,yy+5);g.lineTo(x-5,yy);g.closePath();g.stroke();g.fill();g.fillText(name,x+8,yy+3)}
    g.lineWidth=1}
}
async function tick(){try{const r=await fetch('/api/state',{cache:'no-store'});D=await r.json();render()}
  catch(e){document.getElementById('msg').textContent='Dashboard server not reachable: '+e}}
tick();setInterval(tick,5000);window.addEventListener('resize',render);
</script></body></html>
"""


class ExclusiveServer(ThreadingHTTPServer):
    """Refuses a port another program already listens on. Python's default (SO_REUSEADDR) lets two servers share a
    port on Windows, so a second dashboard would start silently and the two would take turns answering."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--health", help="Health file of the run to show (default: the newest results/t4_live_health*.json)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true", help="Don't open the page in the default browser")
    a = p.parse_args()
    if a.health:
        Handler.health = Path(a.health) if Path(a.health).is_absolute() else REPO / a.health
    url = f"http://127.0.0.1:{a.port}/"
    try:
        srv = ExclusiveServer(("127.0.0.1", a.port), Handler)
    except OSError:
        print(f"Port {a.port} is already in use: the dashboard is probably running already. Opening {url}", flush=True)
        if not a.no_browser:
            webbrowser.open(url)
        return
    print(f"T4 dashboard on {url} (read-only; Ctrl+C to stop)", flush=True)
    if not a.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

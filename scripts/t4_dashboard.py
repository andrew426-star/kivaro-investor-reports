"""Local live dashboard for a T4 sim run, laid out like the T4 workspace: the account (balance, margin, P&L, risk
limits), positions, T4's order book and fills, a depth ladder, a chart with the agent's actions and T4's fills, time
and sales, the quote board, and alerts. It also shows the agent's side: its orders, open trade (entry, stop, target),
P&L, closed trades and each market's log.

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
from trading_agent.t4_client import json_safe  # noqa: E402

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
            "log": flag("--log-out"), "state": flag("--state-file"), "live_orders": "--live-orders" in args,
            "orders": flag("--orders-out"), "journal": flag("--t4-journal-out"), "live": flag("--t4-live-out")}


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


CONTRACT_TO_MARKET = {spec.get("contract_id", m): m for m, spec in MARKETS.items()}


def market_of(market_id: str | None) -> str | None:
    """'XCME_Eq ES (Z26)' -> 'ES' (the runner's market name)."""
    parts = (market_id or "").split()
    return CONTRACT_TO_MARKET.get(parts[1], parts[1]) if len(parts) >= 2 else None


def _ts_ms(ts) -> int | None:
    try:
        s = int(ts.get("seconds") or 0)
        return s * 1000 + int(ts.get("nanos") or 0) // 1_000_000 if s > 0 else None
    except Exception:
        return None


def _dec(d) -> float | None:
    return num(d.get("value")) if isinstance(d, dict) and d.get("value") not in (None, "") else None


def order_from_raw(o: dict) -> dict:
    """An order as --orders-out saved it (T4's raw OrderUpdate, written at exit) in the journal's shape."""
    m = market_of(o.get("marketId"))
    div = float(MARKETS.get(m, {}).get("price_divisor") or 1.0)
    px = lambda d: (lambda v: None if v is None else v / div)(_dec(d))
    return {"type": "order", "uid": o.get("uniqueId"), "market_id": o.get("marketId"), "buy_sell": o.get("buySell"),
            "price_type": o.get("priceType"), "time_type": o.get("timeType"), "volume": _dec(o.get("currentVolume")),
            "fill_volume": _dec(o.get("totalFillVolume")), "working_volume": _dec(o.get("workingVolume")),
            "limit": px(o.get("currentLimitPrice")), "stop": px(o.get("currentStopPrice")), "status": o.get("status"),
            "change": o.get("change"), "detail": o.get("statusDetail"), "tag": o.get("tag"),
            "time": _ts_ms(o.get("time")), "submit_time": _ts_ms(o.get("submitTime")), "user": o.get("userName")}


def t4_records(cfg: dict) -> dict:
    """T4's own order book, fills and events for the run: from the journal (written as they arrive), plus the
    --orders-out files (written at exit; the only order record of runs from before the journal existed)."""
    recs = read_jsonl(path_for(cfg.get("journal"), "ES")) if cfg.get("journal") else []
    orders: dict[str, dict] = {}
    for m in cfg["markets"]:
        for r in read_jsonl(path_for(cfg.get("orders"), m)) if cfg.get("orders") else []:
            o = order_from_raw(r.get("order") or {})
            if o["uid"]:
                orders[o["uid"]] = o
    fills, events = [], []
    for r in recs:
        kind = r.get("type")
        if kind == "order" and r.get("uid"):
            prev = orders.get(r["uid"])
            if prev is None or (r.get("time") or 0) >= (prev.get("time") or 0):
                orders[r["uid"]] = r
        elif kind == "fill":
            fills.append(r)
        elif kind in ("conn", "reject", "account_status"):
            events.append(r)
    by_order: dict[str, list] = {}
    seen = set()
    uniq = []
    for f in fills:   # a reconnect's account snapshot repeats the day's fills
        key = (f.get("order_id"), f.get("trade_id"), f.get("time"), f.get("price"), f.get("volume"))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(f)
        by_order.setdefault(f.get("order_id"), []).append(f)
    out = []
    for o in orders.values():
        fl = by_order.get(o["uid"], [])
        vol = sum(f.get("volume") or 0 for f in fl)
        o = dict(o, market=market_of(o.get("market_id")),
                 avg_fill=(sum((f.get("price") or 0) * (f.get("volume") or 0) for f in fl) / vol) if vol else None)
        out.append(o)
    for f in uniq:
        f["market"] = market_of(f.get("market_id"))
    out.sort(key=lambda o: o.get("submit_time") or o.get("time") or 0)
    return {"orders": out, "fills": uniq, "events": events, "journal": bool(cfg.get("journal")),
            "orders_file": bool(cfg.get("orders"))}


def t4_live(cfg: dict) -> dict | None:
    p = path_for(cfg.get("live"), "ES") if cfg.get("live") else None
    if p is None or not p.exists():
        return None
    for _ in range(3):   # the runner replaces it every second; a read can land mid-replace
        try:
            with p.open("rb") as f:
                return json.loads(f.read().decode("utf-8"))
        except (OSError, ValueError):
            time.sleep(0.05)
    return None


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
                        "markets": [market_state(cfg, m) for m in cfg["markets"]],
                        "t4": t4_live(cfg), "t4rec": t4_records(cfg),
                        "contract_ids": {m: MARKETS.get(m, {}).get("contract_id", m) for m in cfg["markets"]}}
            except Exception as e:   # show the problem on the page rather than a blank screen
                body = {"error": f"{type(e).__name__}: {e}"}
            return self._send(200, json.dumps(json_safe(body), default=str).encode(), "application/json")
        if self.path in ("/", "/index.html"):
            return self._send(200, PAGE_FILE.read_bytes(), "text/html; charset=utf-8")
        self._send(404, b"not found", "text/plain")


PAGE_FILE = Path(__file__).with_name("t4_dashboard.html")   # the page; re-read per request, so edits show on reload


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

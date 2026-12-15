"""T4 simulator/live WebSocket client for ES trading (extracted from ES_TJ_Trader_6.1.html).

Protocol: protobuf binary over WebSocket (t4proto.v2). Auth via loginRequest.apiKey.
Default target is the T4 simulator (sim.t4login.com). Verify with Tyson before live use.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import websockets

T4_ENV = {
    "sim": {"ws": "wss://wss-sim.t4login.com/v2", "api": "https://api-sim.t4login.com"},
}
T4_BUILD = "2026-11-03 separate-brackets-sim+t4"
EXCHANGE_ID = "CME_Eq"
CONTRACT_ID = "ES"
TICK = 0.25
POINT_VALUE = 50.0


def _load_proto():
    desc_path = Path(__file__).with_name("t4_desc.json")
    raw = desc_path.read_bytes()
    for bom in (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff"):
        if raw.startswith(bom):
            raw = raw[len(bom):]
    desc_json = json.loads(raw.decode("utf-8"))
    # The descriptor is a protobufjs JSON root; python's built-in json_format doesn't parse it
    # directly as FileDescriptorSet. Use descriptor_pool from generated-like approach is complex.
    # Instead, keep a thin dynamic approach via protobuf reflection is not available from JSON root.
    # We fall back to protobufjs-like handling by using the `protobuf` npm package? No, Python.
    # Practical fallback: use `blackboxprotobuf`? not installed. So we implement a minimal
    # encoder/decoder by shelling to node with protobufjs for this environment? Node is installed.
    raise RuntimeError(
        "T4_DESC is protobufjs JSON; Python needs generated pb2 or a Node bridge. "
        "Use T4NodeBridge (Node/protobufjs) in this repo."
    )


def json_safe(v):
    """NaN/inf -> None, recursively: T4 leaves prices and volumes empty, which _num reads as NaN."""
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else None
    if isinstance(v, dict):
        return {k: json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [json_safe(x) for x in v]
    return v


class T4NodeBridge:
    """Bridge to Node+protobufjs for encoding/decoding T4 protobuf messages."""

    def __init__(self, desc_path: Optional[Path] = None):
        self.desc_path = desc_path or Path(__file__).with_name("t4_desc.json")
        self.proc: Optional[asyncio.subprocess.Process] = None
        self._lock = asyncio.Lock()

    async def start(self):
        # Prefer the tracked .js bridge; otherwise generate a .txt copy (node runs it as CJS)
        bridge_path = Path(__file__).with_name("t4_proto_bridge.js")
        if not bridge_path.exists():
            bridge_path = bridge_path.with_suffix(".txt")
            if not bridge_path.exists():
                self._write_bridge(bridge_path)
        self.proc = await asyncio.create_subprocess_exec(
            "node", str(bridge_path), str(self.desc_path),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        # wait for ready
        line = await asyncio.wait_for(self.proc.stdout.readline(), 10)
        msg = json.loads(line)
        if not msg.get("ok"):
            raise RuntimeError(f"proto bridge failed: {msg}")

    def _write_bridge(self, path: Path):
        path.write_text(r'''// T4 protobuf bridge: stdin JSON lines -> stdout JSON lines (base64 binary for send)
const fs = require('fs');
const path = require('path');
const descPath = process.argv[2];
let protobuf;
try { protobuf = require('protobufjs'); } catch (e) {
  try { protobuf = require(path.join(process.cwd(), 'node_modules', 'protobufjs')); } catch (e2) {
    console.log(JSON.stringify({ok:false,error:'protobufjs not found. npm i protobufjs'}));
    process.exit(1);
  }
}
const desc = JSON.parse(fs.readFileSync(descPath, 'utf8'));
const root = protobuf.Root.fromJSON(desc);
const CM = root.lookupType('t4proto.v2.service.ClientMessage');
const SM = root.lookupType('t4proto.v2.service.ServerMessage');
const OPT = {defaults:true, longs:Number, enums:Number, oneofs:true};
console.log(JSON.stringify({ok:true}));
const rl = require('readline').createInterface({input: process.stdin});
rl.on('line', (line) => {
  try {
    const req = JSON.parse(line);
    if (req.op === 'encode') {
      const err = CM.verify(req.msg);
      if (err) return console.log(JSON.stringify({id:req.id,error:err}));
      const buf = CM.encode(CM.fromObject(req.msg)).finish();
      console.log(JSON.stringify({id:req.id,bin:Buffer.from(buf).toString('base64')}));
    } else if (req.op === 'decode') {
      const buf = Buffer.from(req.bin, 'base64');
      const msg = SM.toObject(SM.decode(buf), OPT);
      console.log(JSON.stringify({id:req.id,msg}));
    } else if (req.op === 'ping') {
      console.log(JSON.stringify({id:req.id,ok:true}));
    }
  } catch (e) {
    console.log(JSON.stringify({id:(req&&req.id)||null,error:String(e&&e.stack||e)}));
  }
});
''', encoding='utf-8')

    async def _rpc(self, op: str, **kwargs) -> Any:
        if not self.proc or not self.proc.stdin:
            raise RuntimeError("bridge not started")
        async with self._lock:
            rid = str(uuid.uuid4())
            req = {"id": rid, "op": op, **kwargs}
            self.proc.stdin.write((json.dumps(req) + "\n").encode())
            await self.proc.stdin.drain()
            line = await asyncio.wait_for(self.proc.stdout.readline(), 30)
            resp = json.loads(line)
            if resp.get("id") != rid:
                # resync read (simple)
                pass
            if "error" in resp:
                raise RuntimeError(resp["error"])
            return resp

    async def encode(self, msg: dict) -> bytes:
        resp = await self._rpc("encode", msg=msg)
        import base64
        return base64.b64decode(resp["bin"])

    async def decode(self, data: bytes) -> dict:
        import base64
        resp = await self._rpc("decode", bin=base64.b64encode(data).decode())
        return resp["msg"]

    async def stop(self):
        if self.proc:
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            self.proc.terminate()


@dataclass
class LiveBar:
    t: int  # epoch ms, bar start
    o: float
    h: float
    l: float
    c: float
    v: float = 0.0


class BarAggregator:
    """Aggregate trade prints into 5-minute bars (UTC)."""

    def __init__(self, bar_ms: int = 300_000):
        self.bar_ms = bar_ms
        self.current: Optional[LiveBar] = None
        self.history: list[LiveBar] = []
        self.pscale: Optional[float] = None

    def scale_price(self, v: float) -> float:
        if v is None:
            return float("nan")
        if self.pscale is None and v > 100000:
            self.pscale = 100.0
        return v / (self.pscale or 1.0)

    def _num(self, d: Any) -> float:
        if not d:
            return float("nan")
        try:
            v = float(d.get("value") if isinstance(d, dict) else d)
            return v
        except Exception:
            return float("nan")

    def on_trade(self, px: float, vol: float, now_ms: Optional[int] = None) -> Optional[LiveBar]:
        now_ms = now_ms or int(time.time() * 1000)
        bt = (now_ms // self.bar_ms) * self.bar_ms
        completed = None
        if self.current and self.current.t < bt:
            completed = self.current
            self.history.append(completed)
            self.history = self.history[-2000:]
            self.current = None
        if not self.current or self.current.t < bt:
            self.current = LiveBar(t=bt, o=px, h=px, l=px, c=px, v=0.0)
        b = self.current
        b.h = max(b.h, px)
        b.l = min(b.l, px)
        b.c = px
        b.v += vol or 0.0
        return completed

    def lookback_df(self, n: int = 30):
        import pandas as pd
        bars = list(self.history[-n:])
        if self.current:
            bars.append(self.current)
        if not bars:
            return pd.DataFrame()
        return pd.DataFrame([{ "open": b.o, "high": b.h, "low": b.l, "close": b.c, "volume": b.v} for b in bars])


@dataclass
class MarketSpec:
    contract_id: str
    exchange_id: str = EXCHANGE_ID
    market_id: Optional[str] = None      # None: quarterly front month
    roll_days: int = 0                   # roll to the next quarter this many days before the 3rd Friday
    price_divisor: Optional[float] = None  # T4 price units per price point; None: guess (100 above 100000)
    monthly_roll_day: Optional[int] = None  # monthly contract: before this day of the month use the month
    monthly_offset: int = 1                 # this many months ahead (CL 1; crypto 0), else one more


class MarketFeed:
    """One subscribed market on a T4Client: its bars, the account's net position in it, and callbacks."""

    def __init__(self, spec: MarketSpec):
        self.spec = spec
        self.exchange_id = spec.exchange_id
        self.contract_id = spec.contract_id
        self.market_id: Optional[str] = spec.market_id
        self.market_alt: Optional[str] = None
        self.aggregator = BarAggregator(bar_ms=300_000)
        if spec.price_divisor is not None:
            self.aggregator.pscale = spec.price_divisor
        self.net = 0
        self.t4_avg: Optional[float] = None   # T4's average open price of the position (market price units)
        self.t4_upl: Optional[float] = None   # T4's own unrealized / realized P&L in USD (accountPositionProfit)
        self.t4_rpl: Optional[float] = None
        self.on_bar_complete: Optional[Callable[[LiveBar, Any], Any]] = None
        self.bar_target: Any = None          # passed as the 2nd arg of on_bar_complete (the MarketView)
        self.on_log: Optional[Callable[[str], Any]] = None   # per-market log line sink
        # What the T4 screens show for this market, kept for the dashboard's live snapshot (never used for trading):
        self.depth: dict = {}            # bids/offers [[price, volume, orders], ...] best first, mode, time
        self.quote: dict = {}            # last, last_vol, total_volume, open/high/low, settle, vwap, oi, mode
        self.tape: deque = deque(maxlen=100)   # time & sales: [ms, price, volume, aggressor 1 bid / 2 offer]
        self.pos_detail: dict = {}       # T4's position fields: working/day buys and sells, margin, fees, risk

    def matches(self, market_id: Optional[str], contract_id: Optional[str] = None) -> bool:
        if market_id and market_id in (self.market_id, self.market_alt):
            return True
        if market_id:
            parts = market_id.split()
            if len(parts) >= 2 and parts[1] == self.contract_id and parts[0] == f"X{self.exchange_id}":
                return True
            return False
        return contract_id == self.contract_id


@dataclass
class T4ClientConfig:
    api_key: str
    env: str = "sim"
    ws_url: Optional[str] = None
    api_url: Optional[str] = None
    exchange_id: str = EXCHANGE_ID
    contract_id: str = CONTRACT_ID
    market_id: Optional[str] = None  # override
    account_id: Optional[str] = None
    dry_run: bool = True  # route signals to callbacks, do not submit orders
    markets: Optional[list] = None   # list[MarketSpec]: several markets on ONE login (T4 allows one session per key)


class T4Client:
    def __init__(self, config: T4ClientConfig):
        self.config = config
        self.bridge = T4NodeBridge()
        self.ws = None
        self.status = "off"
        self.account_id: Optional[str] = config.account_id
        specs = config.markets or [MarketSpec(config.contract_id, config.exchange_id, config.market_id)]
        self.feeds: list[MarketFeed] = [MarketFeed(s) for s in specs]
        self.accounts: list[dict] = []
        self.raw_orders: dict[str, dict] = {}
        self.on_log: Optional[Callable[[str, str], Any]] = None
        self.was_live = False
        # Oversight data for the dashboard (account, risk, orders, fills); never used for trading decisions.
        self.on_event: Optional[Callable[[dict], Any]] = None   # journal sink: orders, fills, rejects, connection
        self.account: dict = {}          # latest accountUpdate fields
        self.account_profit: dict = {}   # latest accountProfit fields
        self.account_details: dict = {}  # accountDetails: name, limits
        self.last_msg_ms: Optional[int] = None
        self.login_ms: Optional[int] = None
        self._oversight_errors = 0
        self._hb_task = None
        self._stop = asyncio.Event()

    # ---- single-market shorthands (the first feed), as before multi-market support ----
    @property
    def market_id(self):
        return self.feeds[0].market_id

    @property
    def aggregator(self):
        return self.feeds[0].aggregator

    @property
    def net(self):
        return self.feeds[0].net

    @net.setter
    def net(self, v):
        self.feeds[0].net = v

    @property
    def on_bar_complete(self):
        return self.feeds[0].on_bar_complete

    @on_bar_complete.setter
    def on_bar_complete(self, cb):
        self.feeds[0].on_bar_complete = cb

    def log(self, msg: str, kind: str = "info", feed: Optional[MarketFeed] = None):
        """Print a line; a market's line also goes to that market's log, a client-wide line to every market's."""
        ts = datetime.now(timezone.utc).isoformat()
        tag = f"[{feed.contract_id}] " if (feed is not None and len(self.feeds) > 1) else ""
        line = f"[{ts}] [{kind}] {tag}{msg}"
        print(line, flush=True)
        for f in ([feed] if feed is not None else self.feeds):
            if f.on_log:
                f.on_log(f"[{ts}] [{kind}] {msg}")
        if self.on_log:
            self.on_log(msg, kind)

    async def connect(self):
        env = T4_ENV.get(self.config.env, T4_ENV["sim"])
        ws_url = self.config.ws_url or env["ws"]
        await self.bridge.start()
        self.log(f"Connecting to {ws_url} (env={self.config.env}, dry_run={self.config.dry_run})")
        self.status = "connecting"
        async with websockets.connect(ws_url, max_size=8 * 1024 * 1024) as ws:
            self.ws = ws
            await self._send({"loginRequest": {"apiKey": self.config.api_key, "priceFormat": 1}})
            self._hb_task = asyncio.create_task(self._heartbeat())
            try:
                async for raw in ws:
                    if self._stop.is_set():
                        break
                    msg = await self.bridge.decode(raw)
                    await self._handle(msg)
            finally:
                self._hb_task.cancel()
                self.status = "off"
                self._emit({"type": "conn", "status": "disconnected"})

    async def _send(self, obj: dict):
        if not self.ws:
            raise RuntimeError("not connected")
        data = await self.bridge.encode(obj)
        await self.ws.send(data)

    async def _heartbeat(self):
        while not self._stop.is_set():
            try:
                await asyncio.sleep(20)
                await self._send({"heartbeat": {"timestamp": int(time.time() * 1000)}})
            except asyncio.CancelledError:
                return
            except Exception as e:
                self.log(f"heartbeat error: {e}", "warn")

    async def _handle(self, m: dict):
        payload = m.get("payload")
        self.last_msg_ms = int(time.time() * 1000)
        if payload == "loginResponse":
            await self._on_login(m.get("loginResponse") or {})
        elif payload == "marketTrade":
            self._on_market_trade(m.get("marketTrade") or {})
        elif payload == "marketSnapshot":
            snap = m.get("marketSnapshot") or {}
            for x in snap.get("messages") or []:
                if x.get("marketTrade"):
                    self._on_market_trade(x["marketTrade"])
                for key in ("marketDepth", "marketHighLow", "marketSettlement"):
                    if x.get(key):
                        self._oversight(key, x[key])
        elif payload == "accountSnapshot":
            s = m.get("accountSnapshot") or {}
            for x in s.get("messages") or []:
                if x.get("accountPosition"):
                    self._on_position(x["accountPosition"])
                elif x.get("orderStatus"):
                    self._on_order(x["orderStatus"])
                for key in ("accountUpdate", "accountDetails", "orderTrade"):
                    if x.get(key):
                        self._oversight(key, x[key])
        elif payload == "accountPosition":
            self._on_position(m.get("accountPosition") or {})
        elif payload == "accountPositionProfit":
            self._on_profit(m.get("accountPositionProfit") or {})
        elif payload == "orderUpdate":
            self._on_order(m.get("orderUpdate") or {})
        elif payload == "marketSubscribeReject":
            self.log(f"Market subscribe rejected: {m.get('marketSubscribeReject')}", "err")
            self._emit({"type": "reject", "what": "market subscribe", "detail": m.get("marketSubscribeReject")})
        elif payload == "orderBatchReject":
            self.log(f"Order batch rejected: {m.get('orderBatchReject')}", "err")
            self._emit({"type": "reject", "what": "order batch", "detail": m.get("orderBatchReject")})
        elif payload in ("marketDepth", "marketHighLow", "marketSettlement", "accountUpdate", "accountDetails",
                         "accountProfit", "orderTrade"):
            self._oversight(payload, m.get(payload) or {})

    # ---- oversight data (what the T4 screens show), for the dashboard only ----
    def _oversight(self, kind: str, d: dict):
        """Keep a message for the dashboard. Never raises: a surprise in these messages must not touch trading."""
        try:
            getattr(self, "_ov_" + kind)(d)
        except Exception as e:
            self._oversight_errors += 1
            if self._oversight_errors <= 5:
                self.log(f"Could not read a {kind} message for the dashboard: {type(e).__name__}: {e}", "warn")

    def _emit(self, rec: dict):
        if not self.on_event:
            return
        try:
            self.on_event(json_safe({"t": datetime.now(timezone.utc).isoformat(), **rec}))
        except Exception:
            pass

    @staticmethod
    def _ts_ms(ts: Any) -> Optional[int]:
        try:
            s = int(ts.get("seconds") or 0)
            return s * 1000 + int(ts.get("nanos") or 0) // 1_000_000 if s > 0 else None
        except Exception:
            return None

    def _price(self, feed: Optional["MarketFeed"], p: Any) -> Optional[float]:
        v = self._num(p)
        if not (v == v):   # NaN: empty price
            return None
        return feed.aggregator.scale_price(v) if feed is not None else v

    def _ov_marketDepth(self, d: dict):
        feed = self.feed_for(d.get("marketId"))
        if feed is None:
            return

        def side(lines, implied):
            book: dict = {}
            for ln in list(lines or []) + list(implied or []):
                px = self._price(feed, ln.get("price"))
                vol = int(ln.get("volume") or 0)
                if px is None or vol <= 0:
                    continue
                row = book.setdefault(px, [px, 0, 0])
                row[1] += vol
                row[2] += int(ln.get("numOrders") or 0)
            return list(book.values())
        bids = sorted(side(d.get("bids"), d.get("impliedBids")), key=lambda r: -r[0])[:10]
        offers = sorted(side(d.get("offers"), d.get("impliedOffers")), key=lambda r: r[0])[:10]
        feed.depth = {"bids": bids, "offers": offers, "time": self._ts_ms(d.get("time")) or self.last_msg_ms,
                      "mode": d.get("mode")}
        td = d.get("tradeData") or {}
        if td.get("totalTradedVolume"):
            feed.quote["total_volume"] = int(td["totalTradedVolume"])
        if d.get("mode"):   # 0 = undefined: an update that does not change the state
            feed.quote["mode"] = d.get("mode")

    def _ov_marketHighLow(self, d: dict):
        feed = self.feed_for(d.get("marketId"))
        if feed is None:
            return
        for k, name in (("openPrice", "open"), ("highPrice", "high"), ("lowPrice", "low")):
            v = self._price(feed, d.get(k))
            if v is not None:
                feed.quote[name] = v

    def _ov_marketSettlement(self, d: dict):
        feed = self.feed_for(d.get("marketId"))
        if feed is None:
            return
        for k, name in (("settlementPrice", "settle"), ("vwapPrice", "vwap")):
            v = self._price(feed, d.get(k))
            if v is not None:
                feed.quote[name] = v
        if d.get("openInterest"):
            feed.quote["open_interest"] = int(d["openInterest"])
        if d.get("clearedVolume"):
            feed.quote["cleared_volume"] = int(d["clearedVolume"])

    def _ov_accountUpdate(self, d: dict):
        if d.get("accountId") != self.account_id:
            return
        prev = self.account.get("status")
        self.account = {k: d.get(k) for k in ("status", "balance", "rpl", "overnightUpl", "margin", "dayMargin",
                                              "fullMargin", "preTradeMargin", "alertingMargin", "feesAndCommissions",
                                              "premium", "filledDelta", "workingDelta")}
        if prev is not None and prev != d.get("status"):
            self._emit({"type": "account_status", "from": prev, "to": d.get("status")})

    def _ov_accountProfit(self, d: dict):
        if d.get("accountId") != self.account_id:
            return
        self.account_profit = {k: d.get(k) for k in ("upl", "uplTrade", "rpl", "dayUpl", "dayRpl", "warningPl",
                                                     "warningLossLimit", "warningMargin", "totalWorkingOrders",
                                                     "totalWorkingVolume", "isAlertingLiveMargin",
                                                     "isAlertingFullMargin", "availableCash")}
        self.account_profit["time"] = self._ts_ms(d.get("updateTime"))

    def _ov_accountDetails(self, d: dict):
        if d.get("accountId") != self.account_id:
            return
        self.account_details = {k: d.get(k) for k in ("account", "accountName", "displayName", "firm", "enabled",
                                                      "mode", "orderRouting", "minBalance", "lossLimit",
                                                      "dayLossLimit", "lossLimitPc", "dayLossLimitPc", "marginPc",
                                                      "maxAccountPosition", "maxClipSize", "activeTimeStart",
                                                      "activeTimeStop", "warningThresholdPl",
                                                      "warningThresholdLossLimit", "warningThresholdMargin")}

    def _ov_orderTrade(self, d: dict):
        if d.get("accountId") != self.account_id or not d.get("orderId"):
            return
        feed = self.feed_for(d.get("marketId"))
        self._emit({"type": "fill", "market_id": d.get("marketId"), "order_id": d.get("orderId"),
                    "price": self._price(feed, d.get("price")), "volume": self._num(d.get("volume")),
                    "residual": self._num(d.get("residualVolume")), "time": self._ts_ms(d.get("time")),
                    "exchange_time": self._ts_ms(d.get("exchangeTime")), "trade_id": d.get("exchangeTradeId")})

    def _ov_order(self, ou: dict):
        feed = self.feed_for(ou.get("marketId"))
        self._emit({"type": "order", "uid": ou.get("uniqueId"), "market_id": ou.get("marketId"),
                    "buy_sell": ou.get("buySell"), "price_type": ou.get("priceType"), "time_type": ou.get("timeType"),
                    "volume": self._num(ou.get("currentVolume")), "fill_volume": self._num(ou.get("totalFillVolume")),
                    "working_volume": self._num(ou.get("workingVolume")),
                    "limit": self._price(feed, ou.get("currentLimitPrice")),
                    "stop": self._price(feed, ou.get("currentStopPrice")), "status": ou.get("status"),
                    "change": ou.get("change"), "detail": ou.get("statusDetail"), "tag": ou.get("tag"),
                    "update_type": ou.get("updateType"), "time": self._ts_ms(ou.get("time")),
                    "submit_time": self._ts_ms(ou.get("submitTime")), "user": ou.get("userName"),
                    "source": ou.get("orderSource"), "cl_ord_id": ou.get("ClOrdId") or ou.get("tagClOrdId")})

    def snapshot(self) -> dict:
        """Everything the dashboard shows from T4 itself, as plain JSON (no NaN: browsers reject it)."""
        return json_safe({
            "written": int(time.time() * 1000), "status": self.status, "last_msg": self.last_msg_ms,
            "login": self.login_ms, "account_id": self.account_id, "dry_run": self.config.dry_run,
            "account": self.account, "profit": self.account_profit, "details": self.account_details,
            "markets": {f.contract_id: {"market_id": f.market_id, "net": f.net, "avg": f.t4_avg, "upl": f.t4_upl,
                                        "rpl": f.t4_rpl, "position": f.pos_detail, "depth": f.depth,
                                        "quote": f.quote, "tape": list(f.tape)} for f in self.feeds},
        })

    async def _on_login(self, r: dict):
        res = r.get("result", 0)
        if res != 0:
            if self.was_live:
                self.log(f"Session ended by T4 (result={res}): another login with this API key took over. "
                         f"T4 allows one session per key; run every market in ONE runner (--markets).", "err")
            else:
                self.log(f"Login refused: result={res} error={r.get('errorMessage')}", "err")
            self.status = "error"
            self._emit({"type": "conn", "status": "login refused" if not self.was_live else "session taken over",
                        "result": res})
            self._stop.set()
            return
        self.accounts = r.get("accounts") or []
        if not self.account_id and self.accounts:
            self.account_id = self.accounts[0].get("accountId")
        self.log(f"Logged in. accounts={len(self.accounts)} account_id={self.account_id}")
        await self._send({"accountSubscribe": {"subscribe": 2, "subscribeAllAccounts": True, "uplMode": 1}})
        for feed in self.feeds:
            feed.market_id = feed.spec.market_id or self._front_month_id(feed)
            self.log(f"Subscribing market {feed.exchange_id}/{feed.contract_id} {feed.market_id}", feed=feed)
            await self._send({
                "marketSubscribe": {
                    "exchangeId": feed.exchange_id,
                    "contractId": feed.contract_id,
                    "marketId": feed.market_id,
                    "quotes": 2,
                    "ticker": True,
                }
            })
        self.status = "live"
        self.was_live = True
        self.login_ms = int(time.time() * 1000)
        self._emit({"type": "conn", "status": "logged in", "account_id": self.account_id})

    def feed_for(self, market_id: Optional[str], contract_id: Optional[str] = None) -> Optional[MarketFeed]:
        if not market_id and not contract_id and len(self.feeds) == 1:
            return self.feeds[0]          # unlabelled message on a single-market client: as before
        for f in self.feeds:
            if f.matches(market_id, contract_id):
                if market_id and market_id != f.market_id and f.market_alt is None:
                    f.market_alt = market_id
                    self.log(f"Accepting alt market id {market_id}", "warn", feed=f)
                return f
        return None

    def _front_month_id(self, feed: Optional[MarketFeed] = None) -> str:
        """Quarterly (H/M/U/Z) front month, rolled on the 3rd Friday less the feed's roll_days: ES, NQ (0) and
        quarterly FX such as Euro FX, whose contract expires the Monday before the 3rd Wednesday.
        Monthly contracts (e.g. CL) need an explicit market id."""
        codes = {3: "H", 6: "M", 9: "U", 12: "Z"}
        now = datetime.now(timezone.utc)
        f = feed or self.feeds[0]
        if f.spec.monthly_roll_day:
            ahead = f.spec.monthly_offset + (0 if now.day < f.spec.monthly_roll_day else 1)
            month = ((now.month - 1 + ahead) % 12) + 1
            year = now.year + ((now.month - 1 + ahead) // 12)
            return f"X{f.exchange_id} {f.contract_id} ({'FGHJKMNQUVXZ'[month - 1]}{str(year)[2:]})"
        for k in range(12):
            month = ((now.month - 1 + k) % 12) + 1
            year = now.year + ((now.month - 1 + k) // 12)
            if month not in codes:
                continue
            # 3rd Friday
            import calendar
            c = calendar.monthcalendar(year, month)
            fridays = [w[calendar.FRIDAY] for w in c if w[calendar.FRIDAY]]
            fri3 = datetime(year, month, fridays[2], tzinfo=timezone.utc) - timedelta(days=f.spec.roll_days)
            if now < fri3:
                return f"X{f.exchange_id} {f.contract_id} ({codes[month]}{str(year)[2:]})"
        raise RuntimeError("no quarterly front month found; pass a market id")

    def _num(self, d: Any) -> float:
        if not isinstance(d, dict):
            try:
                return float(d)
            except Exception:
                return float("nan")
        try:
            return float(d.get("value"))
        except Exception:
            return float("nan")

    def _on_market_trade(self, tr: dict):
        feed = self.feed_for(tr.get("marketId"), tr.get("contractId"))
        if feed is None:
            return
        if tr.get("dueToSpread"):
            return
        px = feed.aggregator.scale_price(self._num(tr.get("lastTradePrice")))
        vol = self._num(tr.get("lastTradeVolume")) or 0.0
        if not (px == px) or px <= 0:
            return
        try:   # time & sales and the quote, for the dashboard only
            feed.tape.append([self._ts_ms(tr.get("time")) or int(time.time() * 1000), px, vol, tr.get("aggressorSide")])
            feed.quote["last"], feed.quote["last_vol"] = px, vol
            if tr.get("totalTradedVolume"):
                feed.quote["total_volume"] = int(tr["totalTradedVolume"])
            if tr.get("mode"):
                feed.quote["mode"] = tr["mode"]
        except Exception:
            pass
        completed = feed.aggregator.on_trade(px, vol)
        if completed and feed.on_bar_complete:
            feed.on_bar_complete(completed, feed.bar_target if feed.bar_target is not None else self)

    def _on_position(self, p: dict):
        if p.get("accountId") != self.account_id:
            return
        feed = self.feed_for(p.get("marketId"), p.get("contractId"))
        if feed is None:
            return
        buys = int(p.get("buys") or 0)
        sells = int(p.get("sells") or 0)
        feed.net = buys - sells
        try:   # averageOpenPrice is a Price message ({"value": "711450"}), in T4 price units
            avg = self._num(p.get("averageOpenPrice"))
            feed.t4_avg = feed.aggregator.scale_price(avg) if feed.net and avg == avg and avg > 0 else None
        except Exception:
            feed.t4_avg = None
        try:
            feed.pos_detail = {k: p.get(k) for k in ("buys", "sells", "workingBuys", "workingSells", "dayBuys",
                                                     "daySells", "rpl", "margin", "feesAndCommissions",
                                                     "riskStatus", "overnightPosition")}
        except Exception:
            pass
        extra = f" avg={feed.t4_avg}" if feed.t4_avg is not None else ""
        if p.get("rpl") is not None:
            extra += f" rpl={p.get('rpl')}"
        self.log(f"Position update net={feed.net} buys={buys} sells={sells}{extra}", feed=feed)

    def _on_profit(self, p: dict):
        """T4's own P&L for a position (USD). Kept on the feed and shown in each bar's log line; not logged per update."""
        if p.get("accountId") != self.account_id:
            return
        feed = self.feed_for(p.get("marketId"), p.get("contractId"))
        if feed is None:
            return
        for key, attr in (("uplUsd", "t4_upl"), ("rplUsd", "t4_rpl")):
            if p.get(key) is not None:
                try:
                    setattr(feed, attr, float(p[key]))
                except Exception:
                    pass

    def _on_order(self, ou: dict):
        if ou.get("accountId") != self.account_id:
            return
        uid = ou.get("uniqueId")
        if uid:
            self.raw_orders[uid] = ou
        self._oversight("order", ou)
        status = ou.get("status")
        if status == 3:
            self.log(f"Order rejected: {ou.get('statusDetail')} tag={ou.get('tag')}", "err",
                     feed=self.feed_for(ou.get("marketId"), ou.get("contractId")))

    async def submit_market(self, side: str, qty: int, tag: str = "TJ-ENTRY", feed: Optional[MarketFeed] = None):
        feed = feed or self.feeds[0]
        if self.config.dry_run:
            self.log(f"DRY RUN market {side} qty={qty} tag={tag}", "warn", feed=feed)
            return None
        if self.status != "live" or not self.account_id or not feed.market_id:
            self.log("submit_market: not ready", "err", feed=feed)
            return None
        buy_sell = 1 if side.lower() in ("long", "buy") else 2
        order = {
            "buySell": buy_sell,
            "priceType": 0,  # MARKET
            "timeType": 0,
            "volume": {"value": str(qty)},
            "tag": tag,
            "ClOrdId": str(uuid.uuid4()),
        }
        await self._send({
            "orderSubmit": {
                "accountId": self.account_id,
                "marketId": feed.market_id,
                "orderLink": 0,
                "manualOrderIndicator": True,
                "orders": [order],
            }
        })
        self.log(f"Submitted MARKET side={side} qty={qty}", feed=feed)
        return order["ClOrdId"]

    @staticmethod
    def price_msg(feed: MarketFeed, px: float) -> dict:
        """A market price as a T4 Price message, in T4 price units (the inverse of scale_price)."""
        div = feed.aggregator.pscale or feed.spec.price_divisor or 1.0
        return {"value": f"{px * div:.6f}".rstrip("0").rstrip(".")}

    async def submit_limit(self, side: str, qty: int, price: float, tag: str = "TJ-TGT",
                           feed: Optional[MarketFeed] = None):
        """A resting day limit order (the agent's profit target). Returns its ClOrdId, or None if not sent."""
        feed = feed or self.feeds[0]
        if self.config.dry_run:
            self.log(f"DRY RUN limit {side} qty={qty} @ {price} tag={tag}", "warn", feed=feed)
            return None
        if self.status != "live" or not self.account_id or not feed.market_id:
            self.log("submit_limit: not ready", "err", feed=feed)
            return None
        order = {
            "buySell": 1 if side.lower() in ("long", "buy") else 2,
            "priceType": 1,  # LIMIT
            "timeType": 0,   # day order: never left working past the trading day
            "volume": {"value": str(qty)},
            "limitPrice": self.price_msg(feed, price),
            "tag": tag,
            "ClOrdId": str(uuid.uuid4()),
        }
        await self._send({
            "orderSubmit": {
                "accountId": self.account_id,
                "marketId": feed.market_id,
                "orderLink": 0,
                "manualOrderIndicator": True,
                "orders": [order],
            }
        })
        self.log(f"Submitted LIMIT side={side} qty={qty} @ {price} tag={tag}", feed=feed)
        return order["ClOrdId"]

    async def pull_order(self, unique_id: str, feed: Optional[MarketFeed] = None):
        """Cancel a working order by its T4 uniqueId."""
        feed = feed or self.feeds[0]
        if self.config.dry_run or not unique_id:
            return
        await self._send({
            "orderPull": {
                "accountId": self.account_id,
                "marketId": feed.market_id,
                "manualOrderIndicator": True,
                "pulls": [{"uniqueId": unique_id}],
            }
        })
        self.log(f"Pulled order {unique_id}", feed=feed)

    def order_by_clordid(self, cl_ord_id: Optional[str]) -> Optional[dict]:
        """The latest T4 update for the order we submitted with this ClOrdId, once T4 has reported it."""
        if not cl_ord_id:
            return None
        for o in self.raw_orders.values():
            if cl_ord_id in (o.get("ClOrdId"), o.get("tagClOrdId")):
                return o
        return None

    async def flatten(self):
        if self.config.dry_run:
            self.log(f"DRY RUN flatten net={self.net}", "warn")
            return
        if not self.net:
            return
        side = "short" if self.net > 0 else "long"
        qty = abs(self.net)
        buy_sell = 2 if self.net > 0 else 1
        order = {
            "buySell": buy_sell,
            "priceType": 16,  # FLATTEN
            "timeType": 0,
            "volume": {"value": str(qty)},
            "tag": "TJ-FLAT",
            "ClOrdId": str(uuid.uuid4()),
        }
        await self._send({
            "orderSubmit": {
                "accountId": self.account_id,
                "marketId": self.market_id,
                "orderLink": 0,
                "manualOrderIndicator": True,
                "orders": [order],
            }
        })
        self.log("Submitted FLATTEN")

    async def stop(self):
        self._stop.set()
        await self.bridge.stop()


class MarketView:
    """What LiveTraderBridge needs from 'its' client, for one market of a multi-market T4Client:
    net, submit_market, log, dry_run status and an on_bar_complete hook -- all scoped to that market."""

    def __init__(self, client: T4Client, feed: MarketFeed, log_path: Optional[Path] = None):
        self.client = client
        self.feed = feed
        self.config = client.config
        self.log_path = log_path
        feed.bar_target = self
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)

            def _write(line: str):
                with log_path.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
            feed.on_log = _write

    @property
    def label(self):
        return self.feed.contract_id

    @property
    def net(self):
        return self.feed.net

    @property
    def aggregator(self):
        return self.feed.aggregator

    @property
    def status(self):
        return self.client.status

    @property
    def on_bar_complete(self):
        return self.feed.on_bar_complete

    @on_bar_complete.setter
    def on_bar_complete(self, cb):
        self.feed.on_bar_complete = cb

    @property
    def raw_orders(self) -> dict:
        return {u: o for u, o in self.client.raw_orders.items() if self.feed.matches(o.get("marketId"), o.get("contractId"))}

    def log(self, msg: str, kind: str = "info"):
        self.client.log(msg, kind, feed=self.feed)

    async def submit_market(self, side: str, qty: int, tag: str = "TJ-ENTRY"):
        return await self.client.submit_market(side, qty, tag=tag, feed=self.feed)

    async def submit_limit(self, side: str, qty: int, price: float, tag: str = "TJ-TGT"):
        return await self.client.submit_limit(side, qty, price, tag=tag, feed=self.feed)

    async def pull_order(self, unique_id: str):
        return await self.client.pull_order(unique_id, feed=self.feed)

    def order_by_clordid(self, cl_ord_id: Optional[str]) -> Optional[dict]:
        o = self.client.order_by_clordid(cl_ord_id)
        return o if o is not None and self.feed.matches(o.get("marketId"), o.get("contractId")) else None


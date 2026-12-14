import sys, time, subprocess, os, argparse, json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from trading_agent.market_hours import effective_stop

def markets_always_open(live_args) -> bool:
    """True when every --markets market trades around the clock (crypto), so the stop time is not moved."""
    if "--markets" not in live_args:
        return False
    sys.path.insert(0, str(ROOT / "scripts"))
    from run_live_t4 import MARKETS
    names = [m.strip().upper() for m in live_args[live_args.index("--markets") + 1].split(",") if m.strip()]
    return bool(names) and all(MARKETS.get(m, {}).get("hours") == "24x7" for m in names)


def parse_args():
    p = argparse.ArgumentParser(description="Resilient T4 live runner with reconnect/backoff")
    p.add_argument("--max-retries", type=int, default=int(os.environ.get("T4_MAX_RETRIES", "0")), help="0 = infinite")
    p.add_argument("--backoff-initial", type=float, default=float(os.environ.get("T4_BACKOFF_INITIAL", "5")))
    p.add_argument("--backoff-max", type=float, default=float(os.environ.get("T4_BACKOFF_MAX", "120")))
    p.add_argument("--health-file", default=os.environ.get("T4_HEALTH_FILE", "results/t4_live_health.json"))
    p.add_argument("--until", default=None,
                   help="ISO time with offset: keep reconnecting until then, and pass it on as --stop-at")
    p.add_argument("--stop-file", default=None,
                   help="Passed on to the runner; once it exists the supervisor does not reconnect")
    p.add_argument("live_args", nargs=argparse.REMAINDER)
    return p.parse_args()

def write_health(path, **data):
    p = ROOT / path
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **data}
    if "cmd" not in payload and p.exists():
        try:   # keep the run's command line in every update (the dashboard reads the run's files from it)
            payload["cmd"] = json.loads(p.read_text()).get("cmd")
        except Exception:
            pass
    p.write_text(json.dumps(payload, indent=2))

def main():
    args = parse_args()
    live_args = [a for a in args.live_args if a != "--"]
    cmd = [sys.executable, "scripts/run_live_t4.py"] + live_args
    until = None
    if args.until:
        # the child moves a stop in the 17:00-18:00 ET halt / weekend to 16:50 ET; stop reconnecting then too
        until = effective_stop(datetime.fromisoformat(args.until), markets_always_open(live_args))
        cmd += ["--stop-at", args.until]
    stop_file = (ROOT / args.stop_file) if args.stop_file else None
    if stop_file is not None:
        cmd += ["--stop-file", str(stop_file)]
    attempt = 0
    backoff = args.backoff_initial
    while True:
        attempt += 1
        write_health(args.health_file, status="starting", attempt=attempt, cmd=cmd)
        started = time.monotonic()
        rc = subprocess.run(cmd, cwd=ROOT).returncode
        if time.monotonic() - started > 600:
            backoff = args.backoff_initial      # it ran fine for a while: this is a fresh drop, retry quickly
        write_health(args.health_file, status="exited", attempt=attempt, returncode=rc, backoff=backoff)
        if stop_file is not None and stop_file.exists():
            write_health(args.health_file, status="stopped", attempt=attempt, returncode=rc, reason="stop file")
            return 0
        if until is not None:
            if datetime.now(timezone.utc) >= until:
                write_health(args.health_file, status="done", attempt=attempt, returncode=rc)
                return 0
        elif rc == 0:
            return 0
        if rc == 2:
            write_health(args.health_file, status="failed", attempt=attempt, returncode=rc, reason="login refused")
            return rc
        if args.max_retries and attempt >= args.max_retries:
            write_health(args.health_file, status="failed", attempt=attempt, returncode=rc)
            return rc
        print(f"[t4-supervisor] attempt {attempt} exited rc={rc}; reconnecting in {backoff:.1f}s", flush=True)
        for _ in range(int(backoff * 2)):    # a stop file during the backoff ends the run too
            if stop_file is not None and stop_file.exists():
                write_health(args.health_file, status="stopped", attempt=attempt, returncode=rc, reason="stop file")
                return 0
            time.sleep(0.5)
        backoff = min(args.backoff_max, max(args.backoff_initial, backoff * 2))

if __name__ == "__main__":
    raise SystemExit(main())

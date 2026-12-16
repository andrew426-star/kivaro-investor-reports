# Run of the v14 agent against the T4 simulator (v13 with look-back 20, no revenge trades, no panic exits;
# tuned with the 9:25 ET flatten and a fresh look-back each night, as this run does -- see README_AGENT.md v14). DRY-RUN by default: no orders are sent.
# -LiveOrders sends the agents' trades to the sim account (and flattens any position the account holds at start in
# those markets, so use it only on an account dedicated to the agent). Positions are flattened at the stop time.
# Reconnects on drops and stops cleanly at the next 9:30 ET, or earlier with scripts\t4_stop.ps1. Keeps the PC awake while running.
# Needs the key saved once with scripts\t4_save_key.ps1.
#
# -Market ES,NQ runs one agent per market in ONE runner process on ONE T4 login. T4 allows one session per API key:
# two runner processes log each other out, so never start this script twice at the same time.
# NQ runs the ES-tuned agent at $20/point with every point setting x6.4 (NQ's 5-minute bars move about 6.4x ES's points) --
# untuned on NQ. Each market writes its own files (ES keeps the old names, NQ adds _NQ) and its own live log.
# 6E (Euro FX) and CL (crude oil) are scaled the same way from their bar ranges; see MARKETS in run_live_t4.py.
# -Account picks the T4 login: swillson (default; the account that has CL) or kjensen. Each key is its own session,
# so one run per account can go at the same time.
param([string]$Until, [string]$Tag = '', [switch]$LiveOrders,   # -Until/-Tag: overrides for short test runs
      [string[]]$Market = @('ES'),   # ES, NQ, 6E (Euro FX), CL (crude), MBT/MET (micro bitcoin/ether), or several
      [ValidateSet('swillson', 'kjensen')][string]$Account = 'swillson',
      [switch]$Console,   # show the runner's output live in this window as well as logging it
      [switch]$Watch)     # open one window per market that follows that market's live log
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$Market = @($Market | ForEach-Object { $_ -split ',' } | Where-Object { $_ } | ForEach-Object { $_.Trim().ToUpper() } | Select-Object -Unique)
$bad = $Market | Where-Object { $_ -notin @('ES', 'NQ', '6E', 'CL', 'MBT', 'MET') }
if ($bad) { throw "Unknown market(s): $bad (known: ES, NQ, 6E, CL, MBT, MET)" }

$keyFile = Join-Path $env:LOCALAPPDATA $(if ($Account -eq 'kjensen') { 'kivaro\t4_api_key.dpapi' } else { "kivaro\t4_api_key_$Account.dpapi" })
if (-not (Test-Path $keyFile)) { throw "No saved T4 key for $Account. Run scripts\t4_save_key.ps1 first." }
$sec = Get-Content $keyFile | ConvertTo-SecureString
$env:T4_API_KEY = [Net.NetworkCredential]::new('', $sec).Password
$env:PYTHONUNBUFFERED = '1'

# Stop at the next 9:30 ET (end of the night session)
$et = [TimeZoneInfo]::FindSystemTimeZoneById('Eastern Standard Time')
$nowEt = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $et)
$stopEt = $nowEt.Date.AddHours(9.5)
if ($nowEt -ge $stopEt) { $stopEt = $stopEt.AddDays(1) }
if ($Until) { $until = $Until } else { $until = [DateTimeOffset]::new($stopEt, $et.GetUtcOffset($stopEt)).ToString('yyyy-MM-ddTHH:mm:sszzz') }

# Keep the system awake while this process runs (reset automatically when it exits)
Add-Type -Namespace Kivaro -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint f);'
[void][Kivaro.Power]::SetThreadExecutionState([uint32]'0x80000001')   # ES_CONTINUOUS | ES_SYSTEM_REQUIRED

function Get-Suffix([string]$m) { if ($m -eq 'ES') { '' } else { "_$m" } }
$date = $nowEt.ToString('yyyy-MM-dd')
$runStamp = $date + $(if ($Market.Count -eq 1) { Get-Suffix $Market[0] } else { '_' + ($Market -join '_') }) + $Tag
$log = Join-Path $repo "results\t4_night_v14_$runStamp.log"
$err = Join-Path $repo "results\t4_night_v14_$runStamp.err.log"
$py = (Get-Command python).Source
$f = "$date{m}$Tag"      # {m} -> '' for ES, '_NQ' for NQ (filled in by the runner)
# scripts\t4_stop.ps1 -Account <name> creates this file: the runner flattens every market and exits, and is not restarted
$stopFile = "results/t4_stop_$Account.flag"
if (Test-Path $stopFile) { Remove-Item $stopFile -Force }   # a flag left from an earlier stop must not end this run
$argList = @(
    '-u', 'scripts/run_live_t4_resilient.py', '--health-file', "results/t4_live_health_$runStamp.json", '--until', $until,
    '--stop-file', $stopFile, '--',
    '--env', 'sim', '--seed', '42', '--markets', ($Market -join ','),
    '--actions-out', "results/live_actions_v14_t4_$f.jsonl", '--stats-out', "results/live_stats_v14_t4{m}$Tag.jsonl",
    '--bars-out', "results/live_bars_v14_t4_$f.jsonl", '--meta-out', "results/live_meta_v14_t4_$f.jsonl",
    '--orders-out', "results/live_orders_v14_t4_$f.jsonl", '--state-file', "results/live_state_v14_t4_$f.pkl",
    '--log-out', "results/t4_live_v14_$f.log",
    '--t4-journal-out', "results/t4_journal_v14_$runStamp.jsonl", '--t4-live-out', "results/t4_live_snapshot_v14_$runStamp.json",
    '--contracts-fixed', '3', '--size2-prob', '0.5', '--slippage-ticks-per-side', '0',
    '--entry-lookback', '20', '--drag-prob', '0.1', '--remove-prob', '0', '--revenge-prob', '0',
    '--cut-winner-prob', '0', '--cut-winner-min', '1.0', '--cut-winner-max', '2.5',
    '--panic-prob', '0', '--panic-pain-min', '0.8', '--remove-mae-min', '0',
    '--stop-min', '40', '--stop-max', '80', '--target-min', '12', '--target-max', '24', '--drag-min', '40', '--drag-max', '80',
    '--flip-speed-pts', '20', '--flip-speed-bars', '3', '--flip-prob', '0.15', '--flip-back-prob', '0.9', '--max-flips-per-day', '6',
    # tilt sizing: up to 3 more contracts after losses (max 6), full size once the night is down $1,500
    '--tilt-decay', '0.7', '--tilt-loss-ref', '1000', '--tilt-size-extra', '3', '--tilt-max-contracts', '6', '--tilt-day-loss', '1500'
    # never pulls the stop (a mental stop, taken by market order at the bar close after price is through it);
    # profit targets of 12-24 points exit by market order at the bar close (no resting limit): tuned for net $/contract
)
if ($LiveOrders) { $argList += @('--live-orders', '--flatten-orphans') }
"[$((Get-Date).ToString('s'))] starting v14 $($Market -join '+') run on $Account until $until (orders: $(if ($LiveOrders) { 'SENT to sim' } else { 'dry-run' }))" | Add-Content $log

if ($Watch) {
    foreach ($m in $Market) {
        $ml = Join-Path $repo "results\t4_live_v14_$date$(Get-Suffix $m)$Tag.log"
        if (-not (Test-Path $ml)) { New-Item -ItemType File $ml | Out-Null }
        Start-Process powershell.exe -ArgumentList @('-NoProfile', '-NoExit', '-Command',
            "`$host.UI.RawUI.WindowTitle = 'T4 agent $m'; Get-Content -Wait -Tail 60 '$ml'")
    }
    # Live chart page (read-only; follows the newest run). One copy serves every run, so start it only if none is up.
    if (-not (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue)) {
        Start-Process -FilePath $py -ArgumentList @('scripts/t4_dashboard.py') -WorkingDirectory $repo -WindowStyle Minimized
    } else {
        Start-Process 'http://127.0.0.1:8765/'
    }
}
if ($Console) {
    # Watchable: stream the run to this window and to the log (stderr merged in)
    $ErrorActionPreference = 'Continue'
    & $py @argList 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath "$log.part"
    $ErrorActionPreference = 'Stop'
} else {
    Start-Process -FilePath $py -ArgumentList $argList -WorkingDirectory $repo -NoNewWindow -Wait `
        -RedirectStandardOutput "$log.part" -RedirectStandardError $err
}
Get-Content "$log.part" | Add-Content $log
Remove-Item "$log.part"
"[$((Get-Date).ToString('s'))] finished" | Add-Content $log

# Daily replay check per market: rebuild each agent from its recorded bars and confirm every live decision matches
$ErrorActionPreference = 'Continue'
foreach ($m in $Market) {
    "== replay check $m" | Add-Content $log
    & $py scripts/t4_replay_check.py --version v14 --tag "$date$(Get-Suffix $m)$Tag" 2>&1 | ForEach-Object { "$_" } | Add-Content $log
}

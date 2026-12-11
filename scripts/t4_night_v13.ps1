# Run of the v13 agent against the T4 simulator. DRY-RUN by default: no orders are sent.
# -LiveOrders sends the agent's trades to the sim account (and flattens any ES position the account holds at start,
# so use it only on an account dedicated to the agent). The position is flattened at the stop time.
# Reconnects on drops and stops cleanly at the next 9:30 ET. Keeps the PC awake while running.
# Needs the key saved once with scripts\t4_save_key.ps1. Run by the "Kivaro T4 v13 night dry-run" scheduled task.
param([string]$Until, [string]$Tag = '', [switch]$LiveOrders)   # -Until/-Tag: overrides for short test runs
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

$keyFile = Join-Path $env:LOCALAPPDATA 'kivaro\t4_api_key.dpapi'
if (-not (Test-Path $keyFile)) { throw "No saved T4 key. Run scripts\t4_save_key.ps1 first." }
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

$stamp = $nowEt.ToString('yyyy-MM-dd') + $Tag
$log = Join-Path $repo "results\t4_night_v13_$stamp.log"
$err = Join-Path $repo "results\t4_night_v13_$stamp.err.log"
$py = (Get-Command python).Source
$argList = @(
    '-u', 'scripts/run_live_t4_resilient.py', '--health-file', 'results/t4_live_health.json', '--until', $until, '--',
    '--env', 'sim', '--seed', '42',
    '--actions-out', "results/live_actions_v13_t4_$stamp.jsonl", '--stats-out', "results/live_stats_v13_t4$Tag.jsonl",
    '--bars-out', "results/live_bars_v13_t4_$stamp.jsonl", '--meta-out', "results/live_meta_v13_t4_$stamp.jsonl",
    '--orders-out', "results/live_orders_v13_t4_$stamp.jsonl", '--state-file', "results/live_state_v13_t4_$stamp.pkl",
    '--contracts-fixed', '1', '--size2-prob', '0.5', '--slippage-ticks-per-side', '0',
    '--entry-lookback', '4', '--drag-prob', '0.1', '--remove-prob', '0.95', '--revenge-prob', '0.9',
    '--cut-winner-prob', '0', '--cut-winner-min', '1.0', '--cut-winner-max', '2.5',
    '--panic-prob', '0.2', '--panic-pain-min', '0.8', '--remove-mae-min', '0',
    '--stop-min', '40', '--stop-max', '80', '--target-min', '3', '--target-max', '6', '--drag-min', '40', '--drag-max', '80',
    '--flip-speed-pts', '20', '--flip-speed-bars', '3', '--flip-prob', '0.15', '--flip-back-prob', '0.9', '--max-flips-per-day', '6'
)
if ($LiveOrders) { $argList += @('--live-orders', '--flatten-orphans') }
"[$((Get-Date).ToString('s'))] starting v13 run until $until (orders: $(if ($LiveOrders) { 'SENT to sim' } else { 'dry-run' }))" | Add-Content $log
Start-Process -FilePath $py -ArgumentList $argList -WorkingDirectory $repo -NoNewWindow -Wait `
    -RedirectStandardOutput "$log.part" -RedirectStandardError $err
Get-Content "$log.part" | Add-Content $log
Remove-Item "$log.part"
"[$((Get-Date).ToString('s'))] finished" | Add-Content $log

# Daily replay check: rebuild the agent from the recorded bars and confirm every live decision matches
$ErrorActionPreference = 'Continue'
& $py scripts/t4_replay_check.py --tag $stamp 2>&1 | ForEach-Object { "$_" } | Add-Content $log

# Stop a running T4 agent run early, cleanly: -Account swillson|kjensen.
# Creates results\t4_stop_<account>.flag. The runner sees it within 2 seconds, flattens every market it trades
# (market orders, waits up to 30s for the fills), and exits; the supervisor sees the flag and does not reconnect.
# The next t4_night_v14.ps1 run on that account deletes the flag when it starts.
# Use this instead of closing the window or killing python: a killed runner leaves its positions open.
param([ValidateSet('swillson', 'kjensen')][string]$Account = 'swillson', [int]$TimeoutSec = 120)
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$flag = Join-Path $repo "results\t4_stop_$Account.flag"
$pattern = "t4_stop_$Account\.flag"

function Get-Runners { @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -match 'run_live_t4' -and $_.CommandLine -match $pattern }) }

$runners = Get-Runners
if (-not $runners) {
    Write-Host "No $Account run with a stop file is running. (Runs started before t4_stop.ps1 existed cannot be stopped this way;"
    Write-Host "flatten those in T4 with the red X in the Quote Board's Flatten column.)"
    exit 1
}
$started = Get-Date
Set-Content -Path $flag -Value "stop requested $((Get-Date).ToString('s'))"
Write-Host "Stop requested for $Account. Waiting for the runner to flatten and exit (up to $TimeoutSec s)..."
while ((Get-Runners) -and ((Get-Date) - $started).TotalSeconds -lt $TimeoutSec) { Start-Sleep -Seconds 2 }
if (Get-Runners) {
    Write-Host "The runner is still running after $TimeoutSec s. Check its log; do NOT kill it while it is flattening." -ForegroundColor Red
    exit 2
}

# Report each market's flatten from the logs this run wrote
$logs = Get-ChildItem results\t4_live_v14_*.log | Where-Object { $_.LastWriteTime -ge $started.AddMinutes(-1) }
$ok = $true; $reported = 0
foreach ($l in $logs) {
    $line = Select-String -Path $l.FullName -Pattern 'T4 net after end-of-run flatten' | Select-Object -Last 1
    if ($line) {
        Write-Host "$($l.Name): $($line.Line -replace '^.*\] ', '')"
        $reported++
        if ($line.Line -notmatch 'flatten: 0$') { $ok = $false }
    }
}
if ($reported -eq 0) { Write-Host "Stopped. No market held a position to flatten (or the run was a dry run, which sends no orders)." -ForegroundColor Green }
elseif ($ok) { Write-Host "Stopped. Every market reported flat." -ForegroundColor Green }
else { Write-Host "Stopped, but a market did not report flat: check it in T4 (Quote Board, Flatten column)." -ForegroundColor Yellow }

# Flatten leftover positions on a T4 sim account: -Account swillson|kjensen -Market ES,NQ. Logs to results\.
# Do not run it while a runner is live on the same account: T4 allows one session per key.
param([ValidateSet('swillson', 'kjensen')][string]$Account = 'swillson', [string[]]$Market = @('ES'))
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$Market = @($Market | ForEach-Object { $_ -split ',' } | Where-Object { $_ } | ForEach-Object { $_.Trim().ToUpper() })
$keyFile = Join-Path $env:LOCALAPPDATA $(if ($Account -eq 'kjensen') { 'kivaro\t4_api_key.dpapi' } else { "kivaro\t4_api_key_$Account.dpapi" })
$sec = Get-Content $keyFile | ConvertTo-SecureString
$env:T4_API_KEY = [Net.NetworkCredential]::new('', $sec).Password
$log = Join-Path $repo "results\t4_flatten_$Account.log"
"[$((Get-Date).ToString('s'))] flatten $Account $($Market -join ',')" | Add-Content $log
$ErrorActionPreference = 'Continue'
& (Get-Command python).Source scripts/t4_flatten.py --markets ($Market -join ',') 2>&1 | ForEach-Object { "$_" } |
    Where-Object { $_ -notmatch '^\s|^Traceback|^ValueError|^Exception ignored' } | Tee-Object -FilePath $log -Append

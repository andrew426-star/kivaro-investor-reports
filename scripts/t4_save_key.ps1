# One-time: store the T4 API key for unattended runs.
# Encrypted with Windows DPAPI, so only this Windows user on this PC can read it. Kept outside the repo.
# -Name saves a second account's key, e.g. -Name swillson -> t4_api_key_swillson.dpapi.
param([string]$Name = '')
$file = if ($Name) { "t4_api_key_$Name.dpapi" } else { 't4_api_key.dpapi' }
$dir = Join-Path $env:LOCALAPPDATA 'kivaro'
New-Item -ItemType Directory -Force $dir | Out-Null
$sec = Read-Host 'T4 API key (input hidden)' -AsSecureString
if ($sec.Length -eq 0) { Write-Host 'Nothing entered; key not saved.'; exit 1 }
$sec | ConvertFrom-SecureString | Set-Content -Encoding ascii (Join-Path $dir $file)
Write-Host "Saved to $dir\$file (encrypted for this Windows user only)."

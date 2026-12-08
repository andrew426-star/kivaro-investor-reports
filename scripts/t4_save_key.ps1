# One-time: store the T4 API key for unattended runs.
# Encrypted with Windows DPAPI, so only this Windows user on this PC can read it. Kept outside the repo.
$dir = Join-Path $env:LOCALAPPDATA 'kivaro'
New-Item -ItemType Directory -Force $dir | Out-Null
$sec = Read-Host 'T4 API key (input hidden)' -AsSecureString
if ($sec.Length -eq 0) { Write-Host 'Nothing entered; key not saved.'; exit 1 }
$sec | ConvertFrom-SecureString | Set-Content -Encoding ascii (Join-Path $dir 't4_api_key.dpapi')
Write-Host "Saved to $dir\t4_api_key.dpapi (encrypted for this Windows user only)."

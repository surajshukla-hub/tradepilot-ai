<# Creates .env (once), builds and starts TradePilot, and loads the demo data in demo mode.
   Usage: powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 [-Mode demo|research|live] #>
param([ValidateSet('demo', 'research', 'live')][string]$Mode = 'demo', [switch]$ConfigOnly)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)

function New-Random([int]$Length) {
  $chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
  $bytes = New-Object byte[] $Length
  $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
  $rng.GetBytes($bytes); $rng.Dispose()
  -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
}
function Get-Setting([string]$Name) {
  $line = Get-Content .env | Where-Object { $_ -like "$Name=*" } | Select-Object -First 1
  if ($line) { $line.Substring($Name.Length + 1) }
}
function Invoke-Docker {
  & docker @args
  if ($LASTEXITCODE -ne 0) { throw "docker $($args -join ' ') failed" }
}

if (-not $ConfigOnly) {
  if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Docker Desktop is not installed.' }
  $previous = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  & docker info *> $null
  $running = $LASTEXITCODE -eq 0; $ErrorActionPreference = $previous
  if (-not $running) { throw 'Docker Desktop is not running. Start it, wait until it is ready, and run this script again.' }
}
if (Test-Path .env) {
  $have = Get-Setting 'TP_APP_MODE'
  if ($have -ne $Mode) { throw ".env is configured for '$have'. Demo and real data must stay apart: use a second copy of this folder for '$Mode'." }
  Write-Host 'Keeping the existing .env'
} else {
  $values = @{ COMPOSE_PROJECT_NAME = "tradepilot-$Mode"; POSTGRES_PASSWORD = (New-Random 32); TP_APP_MODE = $Mode; TP_SECRET_KEY = (New-Random 48) }
  if ($Mode -eq 'demo') { $values.TP_DEMO_PASSWORD = New-Random 16 }
  else { $values.TP_BOOTSTRAP_OWNER_EMAIL = Read-Host 'Owner email'; $values.TP_BOOTSTRAP_OWNER_PASSWORD = New-Random 20 }
  $lines = Get-Content .env.example | ForEach-Object {
    $name = ($_ -split '=', 2)[0]
    if ($values.ContainsKey($name)) { "$name=$($values[$name])" } else { $_ }
  }
  # UTF-8 without a byte order mark: Docker Compose cannot read the first line otherwise.
  [IO.File]::WriteAllText((Join-Path (Get-Location) '.env'), (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
}
if ($ConfigOnly) { return }
Invoke-Docker compose up -d --build --wait
if ($Mode -eq 'demo') { Invoke-Docker compose exec -T api python -m app.cli seed-demo }
$port = Get-Setting 'TP_PORT'
Write-Host "`nTradePilot is running at http://localhost:$port" -ForegroundColor Green
if ($Mode -eq 'demo') { Write-Host "Sign in as owner@demo.example.invalid with password: $(Get-Setting 'TP_DEMO_PASSWORD')" }
else { Write-Host 'Sign in with the TP_BOOTSTRAP_OWNER_* values from .env, change the password, then delete TP_BOOTSTRAP_OWNER_PASSWORD from .env.' }

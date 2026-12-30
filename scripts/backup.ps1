<# Writes database.dump, files.tar and manifest.txt to backups\<time>. The backup is confidential and not encrypted. #>
param([string]$Folder = 'backups')
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
function Invoke-Docker { & docker @args; if ($LASTEXITCODE -ne 0) { throw "docker $($args -join ' ') failed" } }
$out = Join-Path $Folder (Get-Date -Format 'yyyyMMdd-HHmmss')
New-Item -ItemType Directory -Force $out | Out-Null
Invoke-Docker compose stop worker
try {
  # Files are copied, never piped: Windows PowerShell damages binary data in a pipe.
  Invoke-Docker compose exec -T db pg_dump -U tradepilot -d tradepilot -Fc -f /tmp/database.dump
  Invoke-Docker compose cp db:/tmp/database.dump (Join-Path $out 'database.dump')
  Invoke-Docker compose exec -T db rm -f /tmp/database.dump
  Invoke-Docker compose exec -T api sh -c 'mkdir -p /data/transfer && tar -cf /data/transfer/files.tar -C /data/files .'
  Invoke-Docker compose cp api:/data/transfer/files.tar (Join-Path $out 'files.tar')
  Invoke-Docker compose exec -T api rm -f /data/transfer/files.tar
  $mode = ((Get-Content .env | Where-Object { $_ -like 'TP_APP_MODE=*' }) -split '=', 2)[1]
  $schema = Invoke-Docker compose exec -T db psql -U tradepilot -d tradepilot -Atc 'select version_num from alembic_version'
  $manifest = @("created=$((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'))", "mode=$mode", "schema=$schema")
  foreach ($name in 'database.dump', 'files.tar') { $manifest += "$((Get-FileHash (Join-Path $out $name) -Algorithm SHA256).Hash.ToLower())  $name" }
  [IO.File]::WriteAllText((Join-Path (Resolve-Path $out) 'manifest.txt'), (($manifest -join "`n") + "`n"))
} finally { Invoke-Docker compose start worker }
Write-Host "Backup written to $out"
Write-Host 'Keep TP_SECRET_KEY from .env in a separate safe place. The backup cannot be used without it.'

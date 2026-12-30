<# REPLACES all data of this installation with a backup.   Usage: scripts\restore.ps1 -Folder backups\20261221-120000 -Yes #>
param([Parameter(Mandatory)][string]$Folder, [switch]$Yes)
$ErrorActionPreference = 'Stop'
$source = (Resolve-Path $Folder).Path
Set-Location (Split-Path $PSScriptRoot -Parent)
function Invoke-Docker { & docker @args; if ($LASTEXITCODE -ne 0) { throw "docker $($args -join ' ') failed" } }
if (-not $Yes) { throw 'This deletes the current database and files of this installation. Add -Yes to continue.' }
$manifest = Get-Content (Join-Path $source 'manifest.txt')
$mode = ((Get-Content .env | Where-Object { $_ -like 'TP_APP_MODE=*' }) -split '=', 2)[1]
if ($manifest -notcontains "mode=$mode") { throw 'The backup was made in a different mode.' }
foreach ($name in 'database.dump', 'files.tar') {
  if ($manifest -notcontains "$((Get-FileHash (Join-Path $source $name) -Algorithm SHA256).Hash.ToLower())  $name") { throw "The backup file $name is damaged." }
}
Invoke-Docker compose up -d --wait db
Invoke-Docker compose stop api worker
Invoke-Docker compose cp (Join-Path $source 'database.dump') db:/tmp/database.dump
Invoke-Docker compose exec -T db sh -ec 'dropdb -U tradepilot --force --if-exists tradepilot; createdb -U tradepilot tradepilot; pg_restore -U tradepilot -d tradepilot --exit-on-error --no-owner /tmp/database.dump; rm -f /tmp/database.dump'
Invoke-Docker compose up -d --wait api   # the worker starts after the files are back
Invoke-Docker compose exec -T api mkdir -p /data/transfer
Invoke-Docker compose cp (Join-Path $source 'files.tar') api:/data/transfer/files.tar
Invoke-Docker compose exec -T -u root api chmod 644 /data/transfer/files.tar   # the copy keeps the owner and mode of this computer
Invoke-Docker compose exec -T api sh -ec 'tar -tf /data/transfer/files.tar > /dev/null && rm -rf /data/files/* && tar -xf /data/transfer/files.tar -C /data/files && rm -f /data/transfer/files.tar'
Invoke-Docker compose up -d --wait
Write-Host 'Restored. Schedules and campaigns that were due in the meantime are skipped or paused, not sent.'

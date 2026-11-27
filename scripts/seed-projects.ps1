# Adds the project list to the LIVE database (PowerShell 7, from the repo folder). Idempotent:
# a project that already exists by name is not added again; only its empty fields (links, next
# deliverable, notes) are filled in. Backs up the live database first.
#
#   .\scripts\seed-projects.ps1                         data\projects.seed.yaml -> live
#   .\scripts\seed-projects.ps1 -DryRun                 shows what it would do, writes nothing
#   .\scripts\seed-projects.ps1 -File examples\projects.example.yaml -Project yaver-dev
#                                                       another list / another stack (trying it)
#
# Needs the release with the projects migration (deploy first). The list is personal data:
# data\ is gitignored. "Geri al" in the chat does not reach it; to undo, restore the backup
# this script printed (.\scripts\backup.ps1 restore FILE yaver -Yes, the api stopped).
param(
    [string]$File = "data\projects.seed.yaml",
    [string]$Project,
    [switch]$DryRun
)
. (Join-Path $PSScriptRoot "live-common.ps1")
if ($Project) { $Live.Project = $Project }
$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

$path = if ([IO.Path]::IsPathRooted($File)) { $File } else { Join-Path $Root $File }
if (-not (Test-Path $path)) { throw "no project list at $path" }
$api = Get-ServiceContainer $Live.Project "api"
if (-not $api) { throw "the api of $($Live.Project) is not running" }

Write-Step "Checking the list (dry run in $($Live.Project))"
Get-Content -Raw -Encoding utf8 $path | docker exec -i $api python -m app.services.project_seed - --dry-run
if ($LASTEXITCODE -ne 0) { throw "the list has a problem (see above); nothing was written" }
if ($DryRun) { Write-Ok "dry run only"; exit 0 }

Write-Step "Backing up the database of $($Live.Project)"
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMdd-HHmmss")
$backup = Join-Path $Live.BackupDir "preseed\yaver-preseed-$stamp.sql.gz"
Backup-LiveDb $backup
Write-Ok ("{0} ({1:N0} bytes)" -f $backup, (Get-Item $backup).Length)

Write-Step "Adding the projects"
Get-Content -Raw -Encoding utf8 $path | docker exec -i $api python -m app.services.project_seed -
if ($LASTEXITCODE -ne 0) { throw "seeding failed; the backup is $backup" }
Write-Ok "done - the Projeler tab shows them (backup: $backup)"

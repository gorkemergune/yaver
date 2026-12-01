# Connects Google (Gmail read only + Calendar) once (PowerShell 7, from the repo folder).
# Setup first: docs\tr\google-kurulum.md (Google Cloud project, the two APIs, a "Desktop app"
# OAuth client, your account as a test user, the four GOOGLE_* lines in .env, then deploy).
#
#   .\scripts\google-login.ps1                    opens Google's consent page, waits for "bağlandı"
#   .\scripts\google-login.ps1 -Status            connected?
#   .\scripts\google-login.ps1 -Sync              a calendar sync now
#   .\scripts\google-login.ps1 -Logout            revoke and forget the token
#   .\scripts\google-login.ps1 -NewKey            prints a GOOGLE_TOKEN_KEY value for .env
#   .\scripts\google-login.ps1 -Account nexa      NEXA's inbox instead (Gmail read only: the
#                                                 nexacampus.tech applications); -Status /
#                                                 -Logout work with it too
#   .\scripts\google-login.ps1 -Project yaver-dev another stack (its GOOGLE_REDIRECT_URI must
#                                                 point at that stack's web port)
#
# The token goes into that stack's database, encrypted with GOOGLE_TOKEN_KEY. Nothing secret
# is printed here. An app left in "Testing" on Google's side must log in again every 7 days.
param(
    [string]$Project,
    [switch]$Status,
    [switch]$Sync,
    [switch]$Logout,
    [switch]$NewKey,
    [ValidateSet("google", "nexa")]
    [string]$Account = "google",
    [int]$WaitSeconds = 300
)
. (Join-Path $PSScriptRoot "live-common.ps1")
if ($Project) { $Live.Project = $Project }
$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

$api = Get-ServiceContainer $Live.Project "api"
if (-not $api) { throw "the api of $($Live.Project) is not running" }
function Invoke-Google([string]$Command) {
    $out = docker exec $api python -m app.integrations.google.login $Command --account $Account 2>$null
    return @{ Code = $LASTEXITCODE; Text = ($out | Out-String).Trim() }
}

if ($NewKey) {
    $r = Invoke-Google "key"
    Write-Host "GOOGLE_TOKEN_KEY=$($r.Text)"
    Write-Warn "put it in .env and redeploy; changing it later means logging in again"
    exit 0
}
if ($Status) { $r = Invoke-Google "status"; Write-Host $r.Text; exit $r.Code }
if ($Sync) { $r = Invoke-Google "sync"; Write-Host $r.Text; exit $r.Code }
if ($Logout) { $r = Invoke-Google "logout"; Write-Host $r.Text; exit $r.Code }

Write-Step "Checking the settings of $($Live.Project)"
$check = Invoke-Google "check"
if ($check.Code -ne 0) {
    Write-Warn $check.Text
    throw "add the missing lines to .env (docs\tr\google-kurulum.md), redeploy, run this again"
}
Write-Ok $check.Text

Write-Step "Opening Google's consent page"
$start = Invoke-Google "start"
if ($start.Code -ne 0 -or $start.Text -notmatch '^https://accounts\.google\.com/') { throw "could not start: $($start.Text)" }
Start-Process $start.Text
if ($Account -eq "nexa") {
    Write-Ok "a browser tab opened. Choose the NEXA account (not your own), allow Gmail (read)."
} else {
    Write-Ok "a browser tab opened. Choose your account, allow Gmail (read) and Calendar."
}
Write-Ok "If it did not open, paste this link into the browser:"
Write-Host $start.Text

Write-Step "Waiting for Google (up to $WaitSeconds s)"
$deadline = (Get-Date).AddSeconds($WaitSeconds)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 3
    $state = Invoke-Google "status"
    if ($state.Code -eq 0) {
        Write-Ok $state.Text
        if ($Account -eq "nexa") { exit 0 }
        Write-Step "First calendar sync"
        $first = Invoke-Google "sync"
        Write-Host $first.Text
        exit 0
    }
}
throw "no login within $WaitSeconds s. Did the browser show an error? See docs\tr\google-kurulum.md (Sorunlar)."

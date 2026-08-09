<#
.SYNOPSIS
    Opens Clinical Dictation, starting the servers first if they are not up.

.DESCRIPTION
    Bound to a global hotkey by install-shortcut.ps1. Written to be safe to
    press repeatedly: it checks whether each port is already listening rather
    than spawning duplicates, so pressing the hotkey while the app is already
    running just brings up the browser.

    Server windows are started minimised rather than hidden. A hidden process
    that fails to start leaves the user with a hotkey that silently does
    nothing; minimised means the error is one click away on the taskbar.
#>

param(
    [switch] $Foreground   # keep server output visible instead of minimising
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root 'server\venv\Scripts\python.exe'
$certDir = Join-Path $root 'server\certs'
$useTls = (Test-Path (Join-Path $certDir 'dev-cert.pem')) -and (Test-Path (Join-Path $certDir 'dev-key.pem'))
$scheme = if ($useTls) { 'https' } else { 'http' }
$url = "${scheme}://127.0.0.1:5173"

function Test-Port([int] $Port) {
    $null -ne (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

$style = if ($Foreground) { 'Normal' } else { 'Minimized' }

if (-not (Test-Path $python)) {
    [System.Windows.Forms.MessageBox] | Out-Null
    Write-Host "Backend not set up: $python not found." -ForegroundColor Red
    Write-Host "Run: cd server; python -m venv venv; venv\Scripts\pip install -r requirements.txt"
    Start-Sleep -Seconds 8
    exit 1
}

# -- backend ---------------------------------------------------------------

if (-not (Test-Port 8000)) {
    $args = @('-m', 'uvicorn', 'main:app', '--host', '0.0.0.0', '--port', '8000')
    if ($useTls) {
        $args += @('--ssl-keyfile', 'certs/dev-key.pem', '--ssl-certfile', 'certs/dev-cert.pem')
    }
    Start-Process -FilePath $python -ArgumentList $args `
        -WorkingDirectory (Join-Path $root 'server') -WindowStyle $style
}

# -- frontend --------------------------------------------------------------

if (-not (Test-Port 5173)) {
    Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', 'npm run dev' `
        -WorkingDirectory $root -WindowStyle $style
}

# -- wait, then open -------------------------------------------------------

# Vite takes a moment on a cold start. Opening the browser before it is
# listening produces a connection-refused page that does not refresh itself,
# which looks like the hotkey failed.
for ($i = 0; $i -lt 40; $i++) {
    if (Test-Port 5173) { break }
    Start-Sleep -Milliseconds 500
}

Start-Process $url

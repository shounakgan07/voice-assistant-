<#
.SYNOPSIS
    Installs a Start Menu shortcut with a global Ctrl+Shift+V hotkey.

.DESCRIPTION
    Windows attaches hotkeys to .lnk files, and only honours them when the
    shortcut lives in the Start Menu or on the Desktop — a .lnk anywhere else
    stores the key but never fires it. This writes to the user's Start Menu
    Programs folder, which needs no elevation.

    Only Ctrl+Alt+<key>, Ctrl+Shift+<key> and Ctrl+Alt+Shift+<key> are accepted
    by the shell as shortcut hotkeys.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install-shortcut.ps1
    powershell -ExecutionPolicy Bypass -File scripts\install-shortcut.ps1 -Hotkey "Ctrl+Alt+D"
    powershell -ExecutionPolicy Bypass -File scripts\install-shortcut.ps1 -Remove
#>

param(
    [string] $Hotkey = 'Ctrl+Shift+V',
    [switch] $Remove
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$launcher = Join-Path $root 'scripts\launch.ps1'
$startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$linkPath = Join-Path $startMenu 'Clinical Dictation.lnk'

if ($Remove) {
    if (Test-Path $linkPath) {
        Remove-Item $linkPath
        Write-Host "Removed $linkPath" -ForegroundColor Green
    } else {
        Write-Host "Nothing to remove." -ForegroundColor Yellow
    }
    exit 0
}

if (-not (Test-Path $launcher)) {
    Write-Host "Launcher missing: $launcher" -ForegroundColor Red
    exit 1
}

$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($linkPath)

# -WindowStyle Hidden keeps the launcher's own console from flashing up; the
# server windows it starts have their own visibility, set in launch.ps1.
$link.TargetPath = (Get-Command powershell).Source
$link.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$launcher`""
$link.WorkingDirectory = $root
$link.Description = 'Open Clinical Dictation'
$link.IconLocation = "$((Get-Command powershell).Source),0"
$link.Hotkey = $Hotkey
$link.Save()

Write-Host "Installed." -ForegroundColor Green
Write-Host "  shortcut : $linkPath"
Write-Host "  hotkey   : $Hotkey"
Write-Host ""
Write-Host "Press $Hotkey anywhere in Windows to open the app." -ForegroundColor Cyan
Write-Host "It starts the servers if they are not already running."
Write-Host ""
Write-Host "Note: $Hotkey is 'paste as plain text' in many applications. While this" -ForegroundColor Yellow
Write-Host "shortcut is installed the global binding wins. To use a different key:" -ForegroundColor Yellow
Write-Host "  powershell -ExecutionPolicy Bypass -File scripts\install-shortcut.ps1 -Hotkey `"Ctrl+Alt+D`""
Write-Host "To uninstall:  ...\install-shortcut.ps1 -Remove"

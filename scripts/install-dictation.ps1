<#
.SYNOPSIS
    Installs the desktop dictation tray app so it starts with Windows.

.DESCRIPTION
    No hotkey is attached to the shortcut itself. The tray app registers its own
    keyboard hook, which can express Ctrl+Win -- a chord of modifiers alone,
    which the shell's .lnk hotkeys cannot represent at all. The shortcut here
    exists only to launch it.

    Launched with pythonw.exe so there is no console window. Output goes to
    %LOCALAPPDATA%\VGVox\desktop.log instead.

    -Exe installs the packaged build instead, which is the only mode that works
    on a machine with no Python: the shortcut points straight at the .exe and
    the venv checks are skipped. Build it with
    packaging\vg-vox.spec.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install-dictation.ps1
    powershell -ExecutionPolicy Bypass -File scripts\install-dictation.ps1 -NoStartup
    powershell -ExecutionPolicy Bypass -File scripts\install-dictation.ps1 -Remove
    powershell -ExecutionPolicy Bypass -File scripts\install-dictation.ps1 -Exe dist\VGVox.exe
#>

param(
    [switch] $NoStartup,   # Start Menu entry only, do not run at login
    [switch] $Remove,
    [string] $Exe = ''     # packaged VGVox.exe; skips the venv entirely
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$icon = Join-Path $root 'packaging\vgvox.ico'
$desktop = [Environment]::GetFolderPath('Desktop')
$pythonw = Join-Path $root 'server\venv\Scripts\pythonw.exe'
$python = Join-Path $root 'server\venv\Scripts\python.exe'
$startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$startup = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'

# Desktop as well as Start Menu, because this is an application with a window
# now rather than only a tray icon: it is opened on purpose, not merely left
# running, and something opened on purpose belongs where it can be found.
$name = 'VG Vox.lnk'
$targets = @(
    (Join-Path $desktop $name),
    (Join-Path $startMenu $name),
    (Join-Path $startup $name)   # last, so -NoStartup can drop it
)

# Shortcuts written under earlier names -- before the rename to VG Vox, and
# before there was a window to call it anything but a tray. They point at the same
# entry point, so leaving one behind means two copies launch at login -- the
# second refuses, but only after both have spent seconds loading a model.
$legacyNames = @('VG Vox (tray).lnk', 'Clinical Dictation (tray).lnk')
$legacyTargets = foreach ($legacy in $legacyNames) {
    Join-Path $desktop $legacy
    Join-Path $startMenu $legacy
    Join-Path $startup $legacy
}

if ($Remove) {
    $found = $false
    foreach ($path in ($targets + $legacyTargets)) {
        if (Test-Path $path) { Remove-Item $path; Write-Host "Removed $path" -ForegroundColor Green; $found = $true }
    }
    if (-not $found) { Write-Host "Nothing to remove." -ForegroundColor Yellow }
    exit 0
}

if ($Exe) {
    # Packaged build. Everything is inside the exe, so there is no venv to
    # check and no module to pass -- and nothing here may assume Python exists.
    $target = (Resolve-Path -LiteralPath $Exe -ErrorAction SilentlyContinue)
    if (-not $target) {
        Write-Host "Executable not found: $Exe" -ForegroundColor Red
        Write-Host "Build it: server\venv\Scripts\python.exe -m PyInstaller packaging\vg-vox.spec --noconfirm"
        exit 1
    }
    $target = $target.Path
    $arguments = ''
    $workdir = Split-Path -Parent $target
}
else {
    if (-not (Test-Path $pythonw)) {
        Write-Host "Backend venv not found: $pythonw" -ForegroundColor Red
        Write-Host "Run: cd server; python -m venv venv; venv\Scripts\pip install -r ..\desktop\requirements.txt"
        Write-Host "Or install the packaged build instead:  ...\install-dictation.ps1 -Exe dist\VGVox.exe"
        exit 1
    }

    # Fail here rather than at login with a tray icon that never appears.
    #
    # Asked of python.exe even though the shortcut launches pythonw.exe. They
    # share a venv and therefore an answer, and only one of them can give it:
    # pythonw is a GUI-subsystem binary, so PowerShell does not wait for it and
    # never sets $LASTEXITCODE. The test then read $null -ne 0, which is true,
    # so this check reported a missing sounddevice on every machine including
    # the ones that had it -- and the installer could not be run at all.
    & $python -c "import sounddevice" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "sounddevice is not installed in the venv." -ForegroundColor Red
        Write-Host "Run: server\venv\Scripts\pip install -r desktop\requirements.txt"
        exit 1
    }

    $target = $pythonw
    $arguments = '-m desktop'
    $workdir = $root
}

$wanted = if ($NoStartup) { $targets[0..1] } else { $targets }

foreach ($path in $legacyTargets) {
    if (Test-Path $path) { Remove-Item $path; Write-Host "Removed pre-rename shortcut $path" -ForegroundColor Yellow }
}

$shell = New-Object -ComObject WScript.Shell
foreach ($path in $wanted) {
    $link = $shell.CreateShortcut($path)
    $link.TargetPath = $target
    $link.Arguments = $arguments
    $link.WorkingDirectory = $workdir
    $link.Description = 'VG Vox - radiology dictation and reporting, Ctrl+Win'
    # Set every time, not only when there is something to set. CreateShortcut
    # opens the existing .lnk if there is one, so a property left alone keeps
    # whatever the last install put there -- which is how a shortcut pointing
    # at the packaged exe ended up still drawing its icon out of the source
    # tree, and would have shown a blank square on a machine that had the exe
    # and not the repo.
    if ($Exe) { $link.IconLocation = "$target,0" }      # the exe carries it
    elseif (Test-Path $icon) { $link.IconLocation = $icon }
    else { $link.IconLocation = "$target,0" }
    $link.Save()
    Write-Host "Installed $path" -ForegroundColor Green
}

Write-Host ""
Write-Host "VG Vox is on the Desktop and in the Start menu." -ForegroundColor Cyan
Write-Host "Press Ctrl+Win anywhere in Windows to dictate; press it again to insert." -ForegroundColor Cyan
if (-not $NoStartup) { Write-Host "It will start automatically at your next login." }
Write-Host "Log: $env:LOCALAPPDATA\VGVox\desktop.log"
Write-Host "To uninstall:  ...\install-dictation.ps1 -Remove"

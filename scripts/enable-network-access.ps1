<#
.SYNOPSIS
    Makes the dictation app reachable from other devices on a private network.

.DESCRIPTION
    Three things have to be true before a second device can use the app, and
    none of them are application settings:

      1. The overlay network is up. A stopped ZeroTier service leaves its
         addresses in a Tentative state on Disconnected adapters, so nothing
         can connect to them.
      2. The interface is on a firewall profile that allows inbound traffic.
         Windows blocks inbound by default on the Public profile.
      3. The ports are opened on that profile.

    Requires elevation: starting a service and writing firewall rules both do.

    Rules are scoped to the Private profile deliberately. Opening these ports
    on Public would expose the app on whatever café or hotel Wi-Fi the machine
    later joins, and the app has no authentication.

.EXAMPLE
    # In an elevated PowerShell, from the project root:
    powershell -ExecutionPolicy Bypass -File scripts\enable-network-access.ps1
#>

param(
    [int[]] $Ports = @(8000, 5173),
    [switch] $Revert
)

$ErrorActionPreference = 'Stop'

function Write-Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }
function Write-Ok($text)   { Write-Host "   OK   $text" -ForegroundColor Green }
function Write-Warn($text) { Write-Host "   WARN $text" -ForegroundColor Yellow }
function Write-Bad($text)  { Write-Host "   FAIL $text" -ForegroundColor Red }

# -- elevation -------------------------------------------------------------

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Bad "This script must run elevated."
    Write-Host "   Right-click PowerShell -> Run as administrator, then re-run:"
    Write-Host "   powershell -ExecutionPolicy Bypass -File scripts\enable-network-access.ps1"
    exit 1
}

# -- revert ----------------------------------------------------------------

if ($Revert) {
    Write-Step "Removing firewall rules"
    foreach ($port in $Ports) {
        $name = "Clinical Dictation $port"
        if (Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue) {
            Remove-NetFirewallRule -DisplayName $name
            Write-Ok "removed '$name'"
        } else {
            Write-Ok "'$name' was not present"
        }
    }
    Write-Host "`nDone. The app is now reachable from this machine only.`n"
    exit 0
}

# -- 1. ZeroTier -----------------------------------------------------------

Write-Step "ZeroTier service"
$service = Get-Service -Name 'ZeroTierOneService' -ErrorAction SilentlyContinue
if (-not $service) {
    Write-Warn "not installed - skipping (LAN access will still work)"
} elseif ($service.Status -eq 'Running') {
    Write-Ok "already running"
} else {
    Start-Service ZeroTierOneService
    # The adapters take a few seconds to leave the Tentative state and the
    # addresses are not usable until they do.
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 2
        $up = Get-NetAdapter | Where-Object { $_.Name -like '*ZeroTier*' -and $_.Status -eq 'Up' }
        if ($up) { break }
    }
    $service.Refresh()
    if ($service.Status -eq 'Running') { Write-Ok "started" } else { Write-Bad "failed to start" }
}

# -- 2. Firewall profile per interface -------------------------------------

Write-Step "Network profiles"
$zeroTier = Get-NetAdapter | Where-Object { $_.Name -like '*ZeroTier*' -and $_.Status -eq 'Up' }
if (-not $zeroTier) {
    Write-Warn "no ZeroTier adapter is Up - is the network joined and authorised in ZeroTier Central?"
}
foreach ($adapter in $zeroTier) {
    $profile = Get-NetConnectionProfile -InterfaceAlias $adapter.Name -ErrorAction SilentlyContinue
    if ($profile -and $profile.NetworkCategory -ne 'Private') {
        Set-NetConnectionProfile -InterfaceAlias $adapter.Name -NetworkCategory Private
        Write-Ok "$($adapter.Name) -> Private"
    } elseif ($profile) {
        Write-Ok "$($adapter.Name) already Private"
    }
}

# -- 3. Firewall rules -----------------------------------------------------

Write-Step "Firewall rules (Private profile only)"
foreach ($port in $Ports) {
    $name = "Clinical Dictation $port"
    if (Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue) {
        Write-Ok "'$name' already exists"
    } else {
        New-NetFirewallRule -DisplayName $name -Direction Inbound -LocalPort $port `
            -Protocol TCP -Action Allow -Profile Private | Out-Null
        Write-Ok "allowed TCP $port inbound on Private"
    }
}

# -- 4. Report -------------------------------------------------------------

Write-Step "Reachable addresses"
$addresses = Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object {
        $_.IPAddress -notlike '127.*' -and
        $_.IPAddress -notlike '169.254.*' -and
        $_.AddressState -eq 'Preferred'
    }

if (-not $addresses) {
    Write-Warn "no usable private addresses found"
} else {
    foreach ($address in $addresses) {
        Write-Host ("   https://{0}:5173   ({1})" -f $address.IPAddress, $address.InterfaceAlias)
    }
}

Write-Host @"

Next:
  1. Regenerate the certificate if the addresses above changed:
       server\venv\Scripts\python.exe server\make_cert.py
  2. Start the servers (see README).
  3. On the other device, open one of the URLs above and accept the
     certificate warning once. The microphone will not work until you do —
     browsers only allow it in a secure context.

Note: the app has no authentication. Any device that can route to this
machine can open it and dictate. Undo with:
  powershell -ExecutionPolicy Bypass -File scripts\enable-network-access.ps1 -Revert

"@ -ForegroundColor Gray

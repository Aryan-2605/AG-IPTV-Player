$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Script = Join-Path $ProjectRoot "installer\AG_IPTV.iss"
$Exe = Join-Path $ProjectRoot "dist\AG IPTV\AG IPTV.exe"
$InnoCandidates = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
    "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe"
)
$Inno = $InnoCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1

if (!(Test-Path $Exe)) {
    throw "Build the app first with scripts\build_exe.ps1. Missing $Exe"
}

if (!$Inno) {
    throw "Inno Setup 6 compiler not found. Install Inno Setup, then rerun this script."
}

& $Inno $Script
Write-Host "Installer output: $(Join-Path $ProjectRoot 'installer_output')"

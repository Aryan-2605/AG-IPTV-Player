$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$PyInstaller = Join-Path $ProjectRoot ".venv\Scripts\pyinstaller.exe"
$Spec = Join-Path $ProjectRoot "AG_IPTV.spec"

if (!(Test-Path $Python)) {
    throw "Virtualenv Python not found at $Python"
}

& $Python -m pip install -r (Join-Path $ProjectRoot "requirements.txt")
& $PyInstaller --noconfirm --clean $Spec

$Exe = Join-Path $ProjectRoot "dist\AG IPTV\AG IPTV.exe"
if (!(Test-Path $Exe)) {
    throw "Build finished but exe was not found at $Exe"
}

Write-Host "Built: $Exe"

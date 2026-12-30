# Builds standalone OmniPilot.exe (PyInstaller) and OmniPilot-Setup-0.2.0.exe (Inno Setup)
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    throw "Virtual environment not found at $Py"
}

Write-Host "==> Generating app icon..." -ForegroundColor Cyan
& $Py installer\make_icon.py

Write-Host "==> Building standalone OmniPilot.exe with PyInstaller..." -ForegroundColor Cyan
& $Py -m PyInstaller --noconfirm --clean omnipilot.spec

$IsccCandidates = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$Iscc = $IsccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) {
    throw "Inno Setup 6 (ISCC.exe) not found. Install via: winget install JRSoftware.InnoSetup"
}

Write-Host "==> Compiling Windows Installer with Inno Setup..." -ForegroundColor Cyan
& $Iscc installer\omnipilot.iss

Write-Host "==> Done! Installer ready in: $Root\dist\OmniPilot-Setup-0.2.0.exe" -ForegroundColor Green

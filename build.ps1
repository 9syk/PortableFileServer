param([switch]$Offline)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$python = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    py -3.14 -m venv .venv
    if ($LASTEXITCODE) { throw "Python 3.14 x64 required" }
}
if (-not $Offline) {
    & $python -m pip install -r requirements.txt
    if ($LASTEXITCODE) { throw "Dependency installation failed" }
}
& $python -X utf8 bundle.py
if ($LASTEXITCODE) { throw "Build failed" }

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed.' }
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
& $python -m pip install --upgrade pyinstaller
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller installation failed.' }
& $python -m PyInstaller --noconfirm --clean --onefile --windowed --name CodexTokenMonitor --icon monitor.ico --add-data 'monitor.ico;.' --add-data 'LICENSE;.' monitor.py
if ($LASTEXITCODE -ne 0) { throw 'Build failed.' }
Copy-Item -LiteralPath LICENSE -Destination dist\LICENSE -Force
Compress-Archive -LiteralPath @("dist\CodexTokenMonitor.exe","dist\LICENSE") -DestinationPath "dist\CodexTokenMonitor-windows.zip" -Force
Write-Host "Build complete: dist\CodexTokenMonitor-windows.zip"



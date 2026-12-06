# Windows 打包：powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
if (-not (Test-Path .venv)) { python -m venv .venv }
. .\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pyinstaller --noconfirm qq-assistant.spec
Write-Host "完成：dist\QQAssistant\QQAssistant.exe"

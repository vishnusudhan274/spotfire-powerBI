<# Builds assurebi_agent.exe (one file, no Python/pythonnet needed on the Desktop machine).
   Run ONCE on a Windows machine that has Python 3.10-3.13, then keep the .exe in
   Backend\app\desktop\agent_src\ - the backend then puts it into every package it builds.
   Usage:  .\build_exe.ps1 #>
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)
python -m pip install --quiet pyinstaller pythonnet
python -m PyInstaller --onefile --console --name assurebi_agent `
    --collect-all pythonnet --collect-all clr_loader assurebi_agent.py
Copy-Item -Force "dist\assurebi_agent.exe" ".\assurebi_agent.exe"
Remove-Item -Recurse -Force build, dist, assurebi_agent.spec -ErrorAction SilentlyContinue
Write-Host "Built assurebi_agent.exe. Test it:  .\assurebi_agent.exe --list-ports"

param(
    [string]$Server,
    [string]$RunId,
    [string]$TenantId = "tenant-default",
    [int]$EngineWaitSec = 300,
    [switch]$NoUpload,
    [switch]$NoLaunch,
    [switch]$CloseDesktop
)

$ErrorActionPreference = "Stop"
function Step($m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Fail($m) { Write-Host "`nERROR: $m" -ForegroundColor Red; exit 1 }

# ---- 1. package folder
if ($Server -and $RunId) {
    Step "Downloading the package for run $RunId"
    $dest = Join-Path $env:USERPROFILE "AssureBI\$RunId"
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    $zip = Join-Path $dest "package.zip"
    try {
        Invoke-WebRequest -Uri ($Server.TrimEnd('/') + "/v1/desktop/runs/$RunId/package") `
            -Headers @{ "X-Tenant-Id" = $TenantId } -OutFile $zip -UseBasicParsing
    } catch { Fail "Could not download the package from $Server : $($_.Exception.Message)" }
    foreach ($old in @(Get-ChildItem -Path $dest -Filter *.pbip -File -ErrorAction SilentlyContinue)) {
        $stale = @(Get-Process PBIDesktop -ErrorAction SilentlyContinue |
                   Where-Object { $_.MainWindowTitle -like "*$($old.BaseName)*" })
        if ($stale.Count -gt 0) {
            Write-Host "Closing the earlier Power BI Desktop window for $($old.BaseName) before updating its files ..."
            foreach ($proc in $stale) { [void]$proc.CloseMainWindow() }
            Start-Sleep -Seconds 5
            $stale | Where-Object { -not $_.HasExited } | Stop-Process -Force
            Start-Sleep -Seconds 2
        }
    }
    Expand-Archive -Path $zip -DestinationPath $dest -Force
    $root = $dest
} else {
    $root = Split-Path -Parent $MyInvocation.MyCommand.Path
}

$agentDir = Join-Path $root "assurebi"
if (-not (Test-Path (Join-Path $agentDir "config.json"))) { Fail "assurebi\config.json not found under $root. Run this from the unzipped package." }
$pbip = Get-ChildItem -Path $root -Filter *.pbip -File | Select-Object -First 1
if (-not $pbip) { Fail "No .pbip file found in $root." }

# ---- 2. how to run the agent
$exe = Join-Path $agentDir "assurebi_agent.exe"
if (Test-Path $exe) {
    Step "Using the bundled agent (no Python needed)"
    $agentCmd = $exe; $agentPre = @()
} else {
    Step "Checking Python and pythonnet"
    $py = Get-Command python -ErrorAction SilentlyContinue
    if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
    if (-not $py) { Fail "Python was not found. Install Python 3.10-3.13 from python.org (tick 'Add to PATH'), then run this again." }
    & $py.Source -c "import clr" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Installing pythonnet (one time) ..."
        & $py.Source -m pip install --quiet pythonnet
        if ($LASTEXITCODE -ne 0) { Fail "pip install pythonnet failed. Run it manually:  $($py.Source) -m pip install pythonnet" }
    }
    $agentCmd = $py.Source; $agentPre = @((Join-Path $agentDir "assurebi_agent.py"))
}

# ---- 3. open the model in Power BI Desktop
$started = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - 2
if (-not $NoLaunch) {
    $open = Get-Process PBIDesktop -ErrorAction SilentlyContinue |
            Where-Object { $_.MainWindowTitle -like "*$($pbip.BaseName)*" }
    if ($open) {
        Write-Host "This model is already open in Power BI Desktop - reusing that session."
        $NoLaunch = $true
    }
}
if (-not $NoLaunch) {
    Step "Opening $($pbip.Name) in Power BI Desktop"
    try {
        Start-Process -FilePath $pbip.FullName
    } catch {
        $desk = @("$env:ProgramFiles\Microsoft Power BI Desktop\bin\PBIDesktop.exe",
                  "${env:ProgramFiles(x86)}\Microsoft Power BI Desktop\bin\PBIDesktop.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
        if (-not $desk) {
            $pkg = Get-AppxPackage -Name Microsoft.MicrosoftPowerBIDesktop -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($pkg) { $c = Join-Path $pkg.InstallLocation "bin\PBIDesktop.exe"; if (Test-Path $c) { $desk = $c } }
        }
        if (-not $desk) { Fail "Could not open the .pbip (no file association and PBIDesktop.exe not found). Open it yourself, then run with -NoLaunch." }
        Start-Process -FilePath $desk -ArgumentList "`"$($pbip.FullName)`""
    }
    Write-Host "If Power BI Desktop asks about preview features or trusting the project, accept it (first time only)."
} else {
    $started = 0
}

# ---- 4. wait, refresh, run, upload (all inside the agent)
Step "Waiting for the model, refreshing it and running the validation queries"
$args2 = $agentPre + @("--auto", "--after", "$started", "--wait", "$EngineWaitSec")
if ($NoUpload) { $args2 += "--no-upload" }
Push-Location $agentDir
try { & $agentCmd @args2; $code = $LASTEXITCODE } finally { Pop-Location }

if ($code -eq 0 -and $CloseDesktop) {
    Get-Process PBIDesktop -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowTitle -like "*$($pbip.BaseName)*" } | Stop-Process -Force
}
if ($code -eq 0) {
    Write-Host "`nDone. Results were saved and sent; the AssureBI run continues on its own." -ForegroundColor Green
} else {
    Write-Host "`nThe agent stopped with code $code. Read the message above. Fallback: click Refresh in Desktop and run run_agent.bat." -ForegroundColor Yellow
}
exit $code
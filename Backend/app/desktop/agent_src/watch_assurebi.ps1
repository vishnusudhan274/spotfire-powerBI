param(
    [string]$Server = $env:ASSUREBI_SERVER,
    [string]$TenantId = "tenant-default",
    [int]$PollSec = 10,
    [int]$MaxAgeHours = 6,
    [int]$MaxAttempts = 3,
    [int]$RetryAfterSec = 120,
    [switch]$CloseDesktop
)

$ErrorActionPreference = "Continue"
if (-not $Server) { Write-Host "Give the backend URL with -Server (or set ASSUREBI_SERVER)." -ForegroundColor Red; exit 1 }

$created = $false
$mutex = New-Object System.Threading.Mutex($true, "Local\AssureBIWatcher", [ref]$created)
if (-not $created) { Write-Host "Another AssureBI watcher is already running. Exiting."; exit 0 }

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$runner = Join-Path $here "run_assurebi.ps1"
if (-not (Test-Path $runner)) { Write-Host "run_assurebi.ps1 must be in the same folder as this script." -ForegroundColor Red; exit 1 }

$state = Join-Path $env:USERPROFILE "AssureBI"
New-Item -ItemType Directory -Force -Path $state | Out-Null
$logFile = Join-Path $state "watcher.log"
if ((Test-Path $logFile) -and ((Get-Item $logFile).Length -gt 2MB)) { Move-Item $logFile "$logFile.old" -Force }

function Log([string]$msg, [string]$color = "Gray") {
    $line = "{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    try { Write-Host $line -ForegroundColor $color } catch { }
    try { Add-Content -Path $logFile -Value $line } catch { }
}

$agentName = [uri]::EscapeDataString($env:COMPUTERNAME)
$pendingUrl = $Server.TrimEnd('/') + "/v1/desktop/pending?max_age_hours=$MaxAgeHours&agent=$agentName"

Log ("Power BI Desktop will be " + $(if ($CloseDesktop) { "CLOSED" } else { "LEFT OPEN" }) + " after each successful run.") Cyan
Log "Watching $Server for runs waiting on Power BI Desktop (every $PollSec s). Log: $logFile" Cyan

$warned = $false
while ($true) {
    try {
        $resp = Invoke-RestMethod -Uri $pendingUrl -Headers @{ "X-Tenant-Id" = $TenantId } -UseBasicParsing
        if ($warned) { Log "Backend is reachable again." Green }
        $warned = $false
    } catch {
        if (-not $warned) { Log "Backend not reachable at $Server - will keep trying. ($($_.Exception.Message))" Yellow; $warned = $true }
        Start-Sleep -Seconds $PollSec; continue
    }

    foreach ($r in @($resp.runs)) {
        $rev = 0
        if ($r.PSObject.Properties.Name -contains "revision") { $rev = [int]$r.revision }
        $markerName = if ($rev -gt 0) { "$($r.runId)-r$rev.attempted" } else { "$($r.runId).attempted" }
        $marker = Join-Path $state $markerName

        $content = if (Test-Path $marker) { (Get-Content $marker -Raw).Trim() } else { "" }
        if ($content -eq "ok") { continue }
        $attempts = 0
        if ($content -match '^\d+$') { $attempts = [int]$content }
        elseif ($content) { $attempts = $MaxAttempts }
        if ($attempts -ge $MaxAttempts) { continue }
        if ($attempts -gt 0 -and ((Get-Date) - (Get-Item $marker).LastWriteTime).TotalSeconds -lt $RetryAfterSec) { continue }

        $attempts++
        Set-Content -Path $marker -Value $attempts
        Log "##### Run $($r.runId) revision $rev ($($r.modelName)) - attempt $attempts of $MaxAttempts #####" Green

        $p = @{ Server = $Server; RunId = [string]$r.runId; TenantId = [string]$r.tenantId }
        if ($CloseDesktop) { $p["CloseDesktop"] = $true }

        $global:LASTEXITCODE = 0
        try {
            & $runner @p *>&1 | ForEach-Object { Log "   $_" }
            $code = $LASTEXITCODE
        } catch {
            $code = 1
            Log "Runner error: $($_.Exception.Message)" Red
        }

        if ($code -eq 0) {
            Set-Content -Path $marker -Value "ok"
            Log "Run $($r.runId) finished." Green
        } elseif ($attempts -lt $MaxAttempts) {
            Log "Run $($r.runId) did not finish (code $code). Trying again in $RetryAfterSec s." Yellow
        } else {
            Log "Run $($r.runId) failed $MaxAttempts times (last code $code). Giving up. To try again, delete: $marker" Red
        }
    }
    Start-Sleep -Seconds $PollSec
}
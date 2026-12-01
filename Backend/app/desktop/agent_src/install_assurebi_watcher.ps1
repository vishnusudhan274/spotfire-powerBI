param(
    [string]$Server,
    [string]$TenantId = "tenant-default",
    [int]$PollSec = 5,
    [switch]$CloseDesktop,
    [switch]$Remove
)

$taskName = "AssureBI Watcher"
if ($Remove) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed the '$taskName' task."
    exit 0
}

if (-not $Server) { Write-Host "Give the backend URL with -Server, e.g. -Server http://127.0.0.1:8100" -ForegroundColor Red; exit 1 }
$watcher = Join-Path $PSScriptRoot "watch_assurebi.ps1"
if (-not (Test-Path $watcher)) { Write-Host "watch_assurebi.ps1 must be in the same folder as this installer." -ForegroundColor Red; exit 1 }
if (-not (Test-Path (Join-Path $PSScriptRoot "run_assurebi.ps1"))) { Write-Host "run_assurebi.ps1 must be in the same folder too." -ForegroundColor Red; exit 1 }

$who = "$env:USERDOMAIN\$env:USERNAME"
$argList = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$watcher`" -Server $Server -TenantId $TenantId -PollSec $PollSec"
if ($CloseDesktop) { $argList += " -CloseDesktop" }

$action    = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argList -WorkingDirectory $PSScriptRoot
$trigger   = New-ScheduledTaskTrigger -AtLogOn -User $who
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
             -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $who -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Start-ScheduledTask -TaskName $taskName

Write-Host "Installed. The watcher is running now and will start at every sign-in." -ForegroundColor Green
Write-Host "Log file: $env:USERPROFILE\AssureBI\watcher.log"
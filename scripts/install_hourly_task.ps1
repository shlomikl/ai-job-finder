<#
.SYNOPSIS
  Register or remove a Windows Scheduled Task that runs hourly AI Job Finder refreshes.
#>
param(
  [string]$TaskName = "AIJobFinderHourlyRefresh",
  [int]$IntervalMinutes = 60,
  [string]$WorkingDir = "",
  [string]$PythonExe = "",
  [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

if ($Uninstall) {
  $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  if ($existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task '$TaskName'." -ForegroundColor Yellow
  } else {
    Write-Host "Scheduled task '$TaskName' was not found." -ForegroundColor Gray
  }
  exit 0
}

if (-not $WorkingDir) {
  $WorkingDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}
if (-not $PythonExe) {
  $pyCmd = Get-Command python -ErrorAction Stop
  $PythonExe = $pyCmd.Source
}

$action = New-ScheduledTaskAction -Execute $PythonExe -Argument "-m job_finder refresh" -WorkingDirectory $WorkingDir
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew

Register-ScheduledTask `
  -TaskName $TaskName `
  -Action $action `
  -Trigger $trigger `
  -Settings $settings `
  -Description "Hourly quota-aware job refresh for AI Job Finder (Jobs data: Goozali + Company Career Pages + cached LinkedIn)." `
  -Force | Out-Null

Write-Host "Registered scheduled task '$TaskName' (every $IntervalMinutes min) in '$WorkingDir'." -ForegroundColor Green
Write-Host "Run manually: Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "Uninstall   : .\scripts\install_hourly_task.ps1 -Uninstall"

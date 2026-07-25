param(
    [string]$ConfigPath = 'C:\tmp\homeq_runner_config.json',
    [string]$TaskScript = 'C:\tmp\start_homeq_runner.ps1',
    [switch]$WhatIfCreate
)

$ErrorActionPreference = 'Stop'

$cfg = Get-Content -Raw -LiteralPath $ConfigPath | ConvertFrom-Json

$taskName = if ($cfg.scheduler.task_name) { $cfg.scheduler.task_name } else { 'HomeQDailyRunner' }
$runTimeText = if ($cfg.scheduler.time) { $cfg.scheduler.time } else { '07:00' }
$logDir = if ($cfg.scheduler.log_dir) { $cfg.scheduler.log_dir } else { 'C:\tmp\homeq_runner_logs' }

try {
    $runTime = [DateTime]::ParseExact($runTimeText, 'HH:mm', [Globalization.CultureInfo]::InvariantCulture)
}
catch {
    throw "Invalid scheduler.time in config. Expected HH:mm, got '$runTimeText'."
}
$triggerTime = Get-Date -Hour $runTime.Hour -Minute $runTime.Minute -Second $runTime.Second -Millisecond 0

New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$stdout = Join-Path $logDir 'homeq_daily_runner.out.log'
$stderr = Join-Path $logDir 'homeq_daily_runner.err.log'

$runCommand = 'powershell -NoProfile -NoLogo -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" 1> "{1}" 2> "{2}"' -f $TaskScript, $stdout, $stderr

$action = New-ScheduledTaskAction `
    -Execute (Join-Path $env:WINDIR 'System32\cmd.exe') `
    -Argument ('/c "{0}"' -f $runCommand) `
    -WorkingDirectory 'C:\tmp'

$trigger = New-ScheduledTaskTrigger -Daily -At $triggerTime
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId ('{0}\{1}' -f $env:USERDOMAIN, $env:USERNAME) -LogonType Interactive -RunLevel Limited

if ($WhatIfCreate) {
    Write-Host "[WhatIf] Would register task '$taskName' with:"
    Write-Host "  Time: $runTimeText"
    Write-Host "  User: $env:USERDOMAIN\$env:USERNAME (InteractiveToken, logged on only)"
    Write-Host "  RunWhenLoggedOnOnly: Yes"
    Write-Host "  Start when available: Yes"
    Write-Host "  Ignore new instances: Yes"
    Write-Host "  WakeToRun: No"
    Write-Host "  Run: $TaskScript"
    Write-Host "  Logs: $stdout ; $stderr"
    return
}

Register-ScheduledTask -TaskName $taskName `
    -Description 'HomeQ daily runner (autonomous). Searches and submits applications on schedule when user is logged on.' `
    -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force

Set-ScheduledTask -TaskPath '\' -TaskName $taskName -Settings $settings

Write-Host "Task '$taskName' registered."
Write-Host "- Run mode: only when user is logged on"
Write-Host "- Daily time: $runTimeText"
Write-Host "- Start when available: Yes (missed run executes when system is next available and user is logged on)"
Write-Host "- Multiple instances: IgnoreNew"
Write-Host "- Stdout: $stdout"
Write-Host "- Stderr: $stderr"



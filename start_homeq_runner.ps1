[CmdletBinding()]
param(
    [int]$Top,
    [switch]$DryRun
)

$ErrorActionPreference='Stop'

$python = 'C:\Users\roman\AppData\Local\Programs\Python\Python314\python.exe'
$script = 'C:\tmp\homeq_daily_notifier.py'
$config = 'C:\tmp\homeq_runner_config.json'
$state  = 'C:\tmp\homeq_runner_state'

New-Item -ItemType Directory -Path $state -Force | Out-Null

$args = @('-X','utf8',$script,'--config',$config,'--state-dir',$state)

if($PSBoundParameters.ContainsKey('Top') -and $Top -gt 0){
    $args += @('--top', [string]$Top)
}

if($DryRun){
    $args += '--dry-run'
}

& $python @args

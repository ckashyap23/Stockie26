# Register the intraday service's jobs (intraday_analysis_service/jobs.py) in Windows Task Scheduler, Monday to Friday.
# Alternative: one process running all of them, python -m intraday_analysis_service.scheduler
# Dry run by default: it lists what it would register. Pass -Apply to register.
#   .\register_windows_tasks.ps1                       # show
#   .\register_windows_tasks.ps1 -Apply -SignedIn      # run only while you are signed in
#   .\register_windows_tasks.ps1 -Apply -PromptForCredentials   # run unattended (asks for the Windows password locally)
param([string]$Workspace = 'C:\Cursor_Github\OT_v1', [switch]$Apply, [switch]$SignedIn, [switch]$PromptForCredentials)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $Workspace).Path
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Project Python interpreter is missing.' }
if (-not (Test-Path -LiteralPath (Join-Path $root 'intraday_analysis_service'))) { throw "intraday_analysis_service is not in $root (merge the branch first)." }
if ($SignedIn -and $PromptForCredentials) { throw 'Choose -SignedIn or -PromptForCredentials, not both.' }

$tasks = @(
  @{ Name = 'Stockie - Intraday Momentum Plan';  Job = 'momentum-plan';  At = '09:46' },
  @{ Name = 'Stockie - Intraday Momentum Enter'; Job = 'momentum-enter'; At = '14:45' },
  @{ Name = 'Stockie - Intraday Momentum Exit';  Job = 'momentum-exit';  At = '15:15' }
)
$days = 'Monday','Tuesday','Wednesday','Thursday','Friday'

$credentials = $null
if ($Apply -and $PromptForCredentials) {
  $credentials = Get-Credential -UserName ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -Message 'Windows credentials for the intraday Stockie tasks.'
  if ($null -eq $credentials) { throw 'Cancelled; nothing registered.' }
}

foreach ($t in $tasks) {
  $arguments = '-u -m intraday_analysis_service.jobs --job ' + $t.Job
  if (-not $Apply) { [pscustomobject]@{ Task = $t.Name; At = $t.At; Interpreter = $python; Arguments = $arguments; WorkingDirectory = $root }; continue }
  $action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $root
  $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At $t.At
  # Retries one and two minutes later keep a failed entry or exit inside its window.
  $settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 4) -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 1)
  if ($SignedIn) {
    $principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $t.Name -TaskPath '\' -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
  } elseif ($credentials) {
    Register-ScheduledTask -TaskName $t.Name -TaskPath '\' -Action $action -Trigger $trigger -Settings $settings `
      -User $credentials.UserName -Password $credentials.GetNetworkCredential().Password -Force | Out-Null
  } else {
    throw 'Pass -SignedIn or -PromptForCredentials with -Apply.'
  }
  Write-Output ('Registered ' + $t.Name + ' at ' + $t.At)
}

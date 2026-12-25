# Registers the Windows scheduled task that runs the job applier once a day, from 8:00 AM.
# Run once:  powershell -ExecutionPolicy Bypass -File schedule_8am.ps1
# Remove:    Unregister-ScheduledTask -TaskName "JobAutoApply" -Confirm:$false
#
# Laptops often sleep through 8 AM, so the task also re-checks every hour until 10 PM and
# whenever you sign in or unlock the PC. main.py --daily makes sure it only runs once per day.

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute "$dir\run_daily.bat" -WorkingDirectory $dir

$daily = New-ScheduledTaskTrigger -Daily -At 8:00AM
$hourly = New-ScheduledTaskTrigger -Once -At 8:00AM -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Hours 14)
$daily.Repetition = $hourly.Repetition
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$cls = Get-CimClass -Namespace Root/Microsoft/Windows/TaskScheduler -ClassName MSFT_TaskSessionStateChangeTrigger
$unlock = New-CimInstance -CimClass $cls -ClientOnly
$unlock.StateChange = 8          # session unlock
$unlock.UserId = $user

$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3)

Register-ScheduledTask -TaskName "JobAutoApply" -Action $action -Trigger @($daily, $logon, $unlock) `
    -Settings $settings -Description "Auto-apply to jobs on LinkedIn and Naukri, once a day from 8 AM" -Force | Out-Null

Write-Host "Scheduled: JobAutoApply runs once a day, at the first chance after 8:00 AM."

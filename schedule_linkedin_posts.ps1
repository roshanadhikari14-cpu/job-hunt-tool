# Daily task for the LinkedIn posts tab (Sunday too). The tab's Start button runs this file.
# Remove:  Unregister-ScheduledTask -TaskName "LinkedInPostJobs" -Confirm:$false
#
# Rounds at 8:05, 9:05, 10:05 and 11:05 AM. postjobs.py itself never sends after 12 noon.
$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$action = New-ScheduledTaskAction -Execute "$dir\.venv\Scripts\pythonw.exe" -Argument "postjobs.py daily" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -Daily -At 8:05AM
$repeat = New-ScheduledTaskTrigger -Once -At 8:05AM -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Hours 3 -Minutes 30)
$trigger.Repetition = $repeat.Repetition
$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 4)
Register-ScheduledTask -TaskName "LinkedInPostJobs" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Finds hiring posts on LinkedIn every morning and emails applications, 8 AM to 12 noon" -Force | Out-Null
Write-Host "Scheduled."

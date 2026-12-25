# Weekday task for the Database contact tab. The tab's Start button runs this file.
# Remove:  Unregister-ScheduledTask -TaskName "DatabaseContactMail" -Confirm:$false
#
# Starts at 8:00 AM Monday to Friday and re-checks every hour until 11 AM, in case the PC was off,
# asleep or offline at 8. Nothing is sent after 12 noon. dbcontacts.py itself never goes over the daily number.
# The emails and resumes are written the evening before by the MailPrep task (schedule_mail_prep.ps1).
$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$action = New-ScheduledTaskAction -Execute "$dir\.venv\Scripts\pythonw.exe" -Argument "dbcontacts.py daily" -WorkingDirectory $dir
$days = "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At 8:00AM
$repeat = New-ScheduledTaskTrigger -Once -At 8:00AM -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Hours 3 -Minutes 30)
$trigger.Repetition = $repeat.Repetition
$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 5)
Register-ScheduledTask -TaskName "DatabaseContactMail" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Sends the day's emails from the Database contact tab, Monday to Friday from 8 AM" -Force | Out-Null
Write-Host "Scheduled."

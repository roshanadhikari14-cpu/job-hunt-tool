# Evening task: gets the next morning's emails ready so 8 AM to 12 noon is only sending.
# Remove:  Unregister-ScheduledTask -TaskName "MailPrep" -Confirm:$false
#
# Every day at 7 PM: reads LinkedIn hiring posts, judges them and writes those emails and resumes
# (postjobs.py prep), then writes the Database contact emails and personal resumes (dbcontacts.py prep).
# Nothing is sent here. Doubtful post applications go to Gmail Drafts for you to send yourself.
# If the PC is off or asleep at 7 PM, it runs as soon as the PC is next on.
$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$posts = New-ScheduledTaskAction -Execute "$dir\.venv\Scripts\pythonw.exe" -Argument "postjobs.py prep" -WorkingDirectory $dir
$db = New-ScheduledTaskAction -Execute "$dir\.venv\Scripts\pythonw.exe" -Argument "dbcontacts.py prep" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -Daily -At 7:00PM
$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 6)
Register-ScheduledTask -TaskName "MailPrep" -Action $posts, $db -Trigger $trigger -Settings $settings `
    -Description "Writes the next morning's emails and resumes (LinkedIn posts and Database contact). Sends nothing." -Force | Out-Null
Write-Host "Scheduled."

# Optional helper: registers Windows Task Scheduler jobs for:
#   1) At log on (alerts you immediately when you turn on the PC)
#   2) Daily at 21:00 PKT (60 min before the 22:00 Asia/Karachi posting slot)
#   3) Daily at 21:30 PKT (30 min before the 22:00 Asia/Karachi posting slot)
# Run manually ONLY when you are ready to enable reminders.

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$ScriptPath = Join-Path $ProjectRoot "scripts\approval_reminder.py"

$Action = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$ScriptPath`"" -WorkingDirectory $ProjectRoot

$Triggers = @(
    New-ScheduledTaskTrigger -AtLogOn
    New-ScheduledTaskTrigger -Daily -At "21:00"
    New-ScheduledTaskTrigger -Daily -At "21:30"
)

$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask `
    -TaskName "NatureStudio-ApprovalReminder" `
    -Action $Action `
    -Trigger $Triggers `
    -Settings $Settings `
    -Description "Checks Nature Studio approval queue at PC logon and 30-60 min before 22:00 Asia/Karachi." `
    -Force

Write-Host "Registered scheduled task 'NatureStudio-ApprovalReminder'."

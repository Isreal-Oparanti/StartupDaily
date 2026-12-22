# Registers the Windows scheduled task "Startup Daily Studio" for the signed-in user: it runs
# ensure-running.ps1 at sign-in and every hour, so the studio is up for the daily autopilot.
# Remove it with:  scripts\install-autostart.ps1 -Remove

param([switch]$Remove)
$name = "Startup Daily Studio"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "Removed the scheduled task '$name'."
    exit 0
}

$script = Join-Path $PSScriptRoot "ensure-running.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
$hourly = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddHours(6) -RepetitionInterval (New-TimeSpan -Hours 1)
$triggers = @($hourly)
try { $triggers += New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME" } catch { }
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

try {
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Settings $settings -Principal $principal -Force | Out-Null
} catch {
    # Some PCs only allow the sign-in trigger for administrators; the hourly trigger alone still works.
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $hourly -Settings $settings -Principal $principal -Force | Out-Null
}
$t = Get-ScheduledTask -TaskName $name
Write-Output "Scheduled task '$name' registered with $($t.Triggers.Count) trigger(s)."

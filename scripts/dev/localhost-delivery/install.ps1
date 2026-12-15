[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'PDO\localhost-delivery'
$ProfileFile = Join-Path $env:LOCALAPPDATA 'PDO\development-adoption-20261203\runtime-profile.json'
$profileRecord = Get-Content -Raw -LiteralPath $ProfileFile | ConvertFrom-Json
$python = (Resolve-Path -LiteralPath (Join-Path (Split-Path -Parent $profileRecord.python_executable) 'pythonw.exe')).Path
$control = Join-Path $root 'control'
$taskName = 'PDO Localhost Delivery'
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing -and ($existing.Actions.Count -ne 1 -or $existing.Actions[0].WorkingDirectory -ne $control)) {
  throw 'An unrelated task already owns the task name.'
}
$null = New-Item -ItemType Directory -Force -Path $control
foreach ($file in @('database.py','host_layout.py','notify.js','release.py','runtime.py','update.py','web-dev.mjs')) {
  $original = Join-Path $PSScriptRoot $file
  $installed = Join-Path $control $file
  if (-not (Test-Path -LiteralPath $installed) -or (Get-FileHash -LiteralPath $original).Hash -ne (Get-FileHash -LiteralPath $installed).Hash) {
    if ($existing -and $existing.State -eq 'Running') { throw 'Stop the existing watcher at an idle boundary before changing its controller.' }
    Copy-Item -LiteralPath $original -Destination ($installed + '.new') -Force
    Move-Item -LiteralPath ($installed + '.new') -Destination $installed -Force
  }
}
$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
if ($existing -and $existing.State -eq 'Running') {
  $existing | Select-Object TaskName,State
  return
}
# A hidden, non-elevated per-user task keeps running across terminal closures.
$action = New-ScheduledTaskAction -Execute $python -Argument ('-B "' + (Join-Path $control 'update.py') + '" watch') -WorkingDirectory $control
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$null = Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description 'Show saved primary frontend edits and checked local main commits on the existing PDO loopback installation.' -Force
Start-ScheduledTask -TaskName $taskName
Get-ScheduledTask -TaskName $taskName | Select-Object TaskName,State

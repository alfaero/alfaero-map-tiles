# Registra a publicacao da carta REA na vigencia do ciclo (spec 009).
# Roda em 25/11/2026 21:05 (horario de Brasilia, 26/11 00:05 UTC) e repete de hora em hora por 3 h;
# o publicador nao faz nada antes da vigencia, sem conferencia ok, ou depois de publicado.
# Se o PC estava desligado no horario, roda assim que ligar.
#
# Uso: powershell -ExecutionPolicy Bypass -File register_task.ps1 -StateDir <pasta>
#      powershell -ExecutionPolicy Bypass -File register_task.ps1 -Remove
param([string]$StateDir, [switch]$Remove)

$Name = "Alfaero carta REA 20261126"
if ($Remove) {
    Unregister-ScheduledTask -TaskName $Name -Confirm:$false
    return
}
if (-not $StateDir) { throw "informe -StateDir" }

$Python = (Get-Command python).Source
$Script = Join-Path $PSScriptRoot "publish_rea.py"
$Action = New-ScheduledTaskAction -Execute $Python -Argument "-I `"$Script`" `"$StateDir`"" -WorkingDirectory $env:LOCALAPPDATA
$Trigger = New-ScheduledTaskTrigger -Once -At ([datetime]"2026-11-25 21:05") `
    -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Hours 3)
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $Name -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal `
    -Description "Publica a carta REA conferida na vigencia do AIRAC 26/11/2026 (alfaero-map-tiles/scripts/rea-charts, spec 009)" -Force

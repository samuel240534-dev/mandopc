# Instala Mando PC (lo abre Instalar.bat con permiso de administrador)
# - Copia esta carpeta a "C:\Program Files\MandoPC"
# - Deja Mando PC funcionando solo al encender (tarea "Mando PC", como sistema,
#   asi funciona tambien en la pantalla de bloqueo sin quitar la contrasena)
# - Abre el Firewall solo para redes privadas (tu casa)
$ErrorActionPreference = 'Stop'
$origen = $PSScriptRoot
$destino = Join-Path $env:ProgramFiles 'MandoPC'
Write-Host ''
Write-Host '  Instalando Mando PC...' -ForegroundColor Cyan

# 1. Parar el Mando PC que ya hubiera
try { Stop-ScheduledTask -TaskName 'Mando PC' -ErrorAction Stop } catch {}
Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath -like "$destino\python\*" } |
    ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop } catch {} }
Start-Sleep -Seconds 1

# 2. Copiar los archivos (sin tocar la clave de una instalacion anterior)
if ((Resolve-Path $origen).Path.TrimEnd('\') -ne $destino.TrimEnd('\')) {
    New-Item -ItemType Directory -Force -Path $destino | Out-Null
    robocopy $origen $destino /E /XF clave.txt clave_entregada.txt vigilante.log /NFL /NDL /NJH /NJS /NP | Out-Null
}
Set-Content -Path (Join-Path $destino 'actualizar.txt') -Value 'https://raw.githubusercontent.com/samuel240534-dev/mandopc/main' -Encoding ASCII
$py = Join-Path $destino 'python\pythonw.exe'
$py2 = Join-Path $destino 'python\python.exe'

# 3. Firewall: permitir Mando PC en redes privadas
foreach ($n in 'Mando PC (pythonw)', 'Mando PC (python)') { Remove-NetFirewallRule -DisplayName $n -ErrorAction SilentlyContinue }
New-NetFirewallRule -DisplayName 'Mando PC (pythonw)' -Direction Inbound -Action Allow -Program $py -Profile Private, Domain | Out-Null
New-NetFirewallRule -DisplayName 'Mando PC (python)' -Direction Inbound -Action Allow -Program $py2 -Profile Private, Domain | Out-Null

# 4. Quitar el arranque antiguo (acceso directo en Inicio), si lo hubiera
$viejo = Join-Path ([Environment]::GetFolderPath('CommonStartup')) 'Mando PC.lnk'
if (Test-Path $viejo) { Remove-Item $viejo -Force }

# 5. Tarea al encender el PC, como sistema y sin limite de tiempo
$accion = New-ScheduledTaskAction -Execute $py -Argument ('"' + (Join-Path $destino 'vigilante.py') + '"') -WorkingDirectory $destino
$cuando = New-ScheduledTaskTrigger -AtStartup
$ajustes = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
Register-ScheduledTask -TaskName 'Mando PC' -Action $accion -Trigger $cuando -Settings $ajustes -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
Start-ScheduledTask -TaskName 'Mando PC'

Write-Host ''
Write-Host '  Listo. Mando PC ya esta funcionando y se abrira solo cada vez que enciendas el PC.' -ForegroundColor Green
Write-Host '  Abre la app Mando PC en el movil (en el mismo Wi-Fi) y toca tu ordenador.'
Write-Host ''

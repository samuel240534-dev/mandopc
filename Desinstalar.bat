@echo off
rem Quita Mando PC del ordenador. Pide permiso de administrador.
net session >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
echo Quitando Mando PC...
powershell -NoProfile -Command "try{Stop-ScheduledTask -TaskName 'Mando PC'}catch{}; Unregister-ScheduledTask -TaskName 'Mando PC' -Confirm:$false -ErrorAction SilentlyContinue; $d=Join-Path $env:ProgramFiles 'MandoPC'; Get-CimInstance Win32_Process | ?{ $_.ExecutablePath -like ($d+'\python\*') } | %%{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Remove-NetFirewallRule -DisplayName 'Mando PC (pythonw)','Mando PC (python)' -ErrorAction SilentlyContinue"
cd /d "%TEMP%"
rmdir /s /q "%ProgramFiles%\MandoPC"
echo.
echo Listo: Mando PC se ha quitado del ordenador.
pause

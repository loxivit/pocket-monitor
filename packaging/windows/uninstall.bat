@echo off
setlocal EnableExtensions
title Pocket Monitor - uninstall
rem Needs admin once, to remove the two scheduled tasks the app made.
net session >nul 2>&1
if not errorlevel 1 goto :admin
powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
exit /b
:admin
set "DEST=%LOCALAPPDATA%\Programs\3DS Monitor"
echo.
echo  First quit Pocket Monitor: right-click the 3DS icon by the clock, Quit.
pause
schtasks /delete /tn "3DS Monitor - display on" /f >nul 2>&1
schtasks /delete /tn "3DS Monitor - display off" /f >nul 2>&1
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "3DS Monitor" /f >nul 2>&1
powershell -NoProfile -Command "foreach ($f in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) { foreach ($n in 'Pocket Monitor.lnk', '3DS Monitor.lnk') { Remove-Item -LiteralPath (Join-Path $f $n) -ErrorAction SilentlyContinue } }"
if exist "%DEST%" rmdir /s /q "%DEST%"
echo.
choice /c YN /m " Also delete settings, pairing and stream deck layout"
if errorlevel 2 goto :done
if exist "%APPDATA%\3DS Monitor" rmdir /s /q "%APPDATA%\3DS Monitor"
:done
echo.
echo  Removed. The Virtual Display Driver is separate: if you don't want it
echo  any more, open Device Manager, Display adapters, and uninstall it there.
pause

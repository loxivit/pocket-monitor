@echo off
setlocal EnableExtensions
title Pocket Monitor - uninstall
rem Everything of this user goes first, without admin. If another account's password were needed
rem for admin, Windows would look in that account's folders and leave the app here.
set "DEST=%LOCALAPPDATA%\Programs\3DS Monitor"
echo.
echo  First quit Pocket Monitor: right-click the 3DS icon by the clock, Quit.
pause
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "3DS Monitor" /f >nul 2>&1
powershell -NoProfile -Command "foreach ($f in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) { foreach ($n in 'Pocket Monitor.lnk', '3DS Monitor.lnk') { Remove-Item -LiteralPath (Join-Path $f $n) -ErrorAction SilentlyContinue } }"
if exist "%DEST%" rmdir /s /q "%DEST%"
echo.
choice /c YN /m " Also delete settings, pairing and stream deck layout"
if errorlevel 2 goto :tasks
if exist "%APPDATA%\3DS Monitor" rmdir /s /q "%APPDATA%\3DS Monitor"
:tasks
schtasks /query /tn "3DS Monitor - display on" >nul 2>&1
if errorlevel 1 goto :result
echo.
echo  Windows now asks for admin, to remove the two scheduled tasks the app made.
powershell -NoProfile -Command "Start-Process cmd.exe -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '/c schtasks /delete /tn \"3DS Monitor - display on\" /f & schtasks /delete /tn \"3DS Monitor - display off\" /f'"
:result
echo.
if exist "%DEST%" goto :in_use
schtasks /query /tn "3DS Monitor - display on" >nul 2>&1
if not errorlevel 1 goto :tasks_left
echo  Removed. The Virtual Display Driver is separate: if you don't want it
echo  any more, open Device Manager, Display adapters, and uninstall it there.
pause
exit /b
:in_use
echo  Not everything could be removed, probably because Pocket Monitor is still
echo  running. Quit it, then run this again.
pause
exit /b
:tasks_left
echo  The app is gone, but its two scheduled tasks are still there, because they
echo  need admin. Run this again and say Yes to remove them.
pause

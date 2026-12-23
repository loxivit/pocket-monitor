@echo off
setlocal EnableExtensions
title Pocket Monitor - install
cd /d "%~dp0"
set "DEST=%LOCALAPPDATA%\Programs\3DS Monitor"

echo.
echo  Pocket Monitor installer
echo  ------------------------
echo  Installs to: %DEST%
echo  No admin needed for this part. Takes a few minutes the first time.
echo.

rem ---------------------------------------------------------------- Python
set "PY="
py -3.13 -c "import sys" >nul 2>&1 && set "PY=py -3.13"
if not defined PY py -3.12 -c "import sys" >nul 2>&1 && set "PY=py -3.12"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1 && set "PY=python"
if defined PY goto :have_python

echo  Python not found. Installing Python 3.13 for your user account...
winget install -e --id Python.Python.3.13 --scope user --silent --accept-package-agreements --accept-source-agreements
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if defined PY goto :have_python
echo.
echo  Could not install Python automatically.
echo  Install Python 3.13 from https://www.python.org/downloads/
echo  - tick "Add python.exe to PATH" - then run install.bat again.
goto :fail

:have_python
echo  Using Python: %PY%

rem ---------------------------------------------------------------- running copy
:check_running
rem errorlevel 1 if the app is running (it holds this name while it runs)
powershell -NoProfile -Command "$m = $null; if ([Threading.Mutex]::TryOpenExisting('Local\3DSMonitorTray', [ref]$m)) { exit 1 }"
if not errorlevel 1 goto :not_running
echo.
echo  Pocket Monitor is running. Right-click its icon by the clock, choose Quit,
echo  then come back here.
pause
goto :check_running
:not_running

rem ---------------------------------------------------------------- files
if not exist "%DEST%" mkdir "%DEST%"
xcopy /e /i /y /q "files\app" "%DEST%\app" >nul
if errorlevel 1 goto :fail
copy /y "files\3ds\3ds-monitor.3dsx" "%DEST%\3ds-monitor.3dsx" >nul

rem ---------------------------------------------------------------- packages
if exist "%DEST%\venv\Scripts\python.exe" goto :have_venv
echo  Creating a private Python environment...
%PY% -m venv "%DEST%\venv"
if errorlevel 1 goto :fail
:have_venv
echo  Installing packages (video encoder, capture, tray icon, media controls)...
"%DEST%\venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade pip
"%DEST%\venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r "%DEST%\app\requirements.txt"
if errorlevel 1 goto :fail

rem ---------------------------------------------------------------- virtual display driver
set "DRIVER=ok"
call :driver_check
if not errorlevel 1 goto :driver_ready
echo.
echo  Installing the Virtual Display Driver (makes the extra monitor).
echo  Windows asks for admin: say Yes. If it then asks "Would you like to install
echo  this device software?", choose Install (it can open behind other windows).
powershell -NoProfile -ExecutionPolicy Bypass -File "files\install-driver.ps1"
call :driver_check
if errorlevel 1 set "DRIVER="
:driver_ready
if defined DRIVER echo  Virtual display ready, set to 800x480.

rem ---------------------------------------------------------------- shortcuts + start
powershell -NoProfile -ExecutionPolicy Bypass -File "files\make-shortcuts.ps1" -Dest "%DEST%"
echo.
echo  Installed. Starting Pocket Monitor (look for the 3DS icon by the clock).
echo  - Windows asks once for admin: say Yes (it sets up switching the virtual display on/off).
echo  - If the firewall asks about Python: allow it on Private networks.
start "" "%DEST%\venv\Scripts\pythonw.exe" "%DEST%\app\3DS Monitor.pyw"
echo.
echo  Last step: copy 3ds-monitor.3dsx (folder opening now) to the 3DS SD card, in sdmc:/3ds/
explorer "%DEST%"
echo.
if defined DRIVER goto :finished
echo  *** NOT FINISHED: the extra monitor isn't there yet, so the 3DS can't show it. ***
echo  Do "If the extra monitor couldn't be installed" in START HERE.txt,
echo  then run install.bat again.
echo.
:finished
pause
exit /b 0

:driver_check
rem errorlevel 0 if the driver works and has our settings
powershell -NoProfile -ExecutionPolicy Bypass -File "files\install-driver.ps1" -Check >nul 2>&1
exit /b %errorlevel%

:fail
echo.
echo  Install did not finish. For help, copy the text in this window to
echo  https://github.com/loxivit/pocket-monitor/issues
pause
exit /b 1

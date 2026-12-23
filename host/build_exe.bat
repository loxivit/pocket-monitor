@echo off
rem Builds "dist\Pocket Monitor\Pocket Monitor.exe" (no console window).
rem Optional: double-clicking "3DS Monitor.pyw" does the same thing without building.
cd /d "%~dp0"
python -m pip install pyinstaller || goto :err
python -m PyInstaller --noconfirm --noconsole --onedir --name "Pocket Monitor" --icon ..\art\pocket-monitor.ico ^
  --hidden-import pystray._win32 --collect-submodules dxcam --collect-submodules winrt ^
  --hidden-import pycaw.pycaw --hidden-import media --hidden-import browser --hidden-import deck --hidden-import glass --hidden-import vdd --hidden-import pairing --hidden-import siteedit ^
  "3DS Monitor.pyw" || goto :err
echo.
echo Built: %~dp0dist\Pocket Monitor\Pocket Monitor.exe
pause
exit /b 0
:err
echo.
echo Build failed. Send the output above to Claude.
pause
exit /b 1

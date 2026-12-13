@echo off
setlocal
echo === Building CoolerTray ===
call "%~dp0CoolerTray\build.cmd"
if errorlevel 1 exit /b 1

echo === Building NagCloser ===
call "%~dp0NagCloser\build.cmd"
if errorlevel 1 exit /b 1

echo.
echo [ALL OK] Generated:
echo   - %~dp0CoolerTray\CoolerTray.exe
echo   - %~dp0NagCloser\NagCloser.exe

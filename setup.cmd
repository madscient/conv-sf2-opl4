@echo off
rem Double-click to set up. "setup.cmd nopause" does not wait for a key at the end.
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
set RC=%ERRORLEVEL%
if /i not "%~1"=="nopause" pause
exit /b %RC%

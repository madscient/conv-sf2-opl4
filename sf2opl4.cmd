@echo off
rem No argument, or an .sf2 / project file: open the window. Otherwise: run as a command.
setlocal
set "VENV=%~dp0.runtime\venv\Scripts"
if not exist "%VENV%\python.exe" (
  echo Run setup.cmd first.
  pause
  exit /b 1
)
set "PYTHONPATH=%~dp0"
set "PYTHONUTF8=1"
if "%~1"=="" goto window
if /i "%~x1"==".sf2" goto window
if /i "%~x1"==".sf2opl4" goto window
"%VENV%\python.exe" -m sf2opl4 %*
exit /b %ERRORLEVEL%
:window
start "" "%VENV%\pythonw.exe" -m sf2opl4 gui %1

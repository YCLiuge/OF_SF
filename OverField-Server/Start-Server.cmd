@echo off
setlocal
"%~dp0runtime-win64\python.exe" -B "%~dp0of.py" --owner-panel %*
set "rc=%errorlevel%"
if not "%rc%"=="0" if "%~1"=="" pause
exit /b %rc%

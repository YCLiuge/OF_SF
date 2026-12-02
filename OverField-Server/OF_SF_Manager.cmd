@echo off
setlocal
"%~dp0runtime-win64\python.exe" -I -B -X utf8 "%~dp0OF_SF_Manager\open_manager.py" %*
if errorlevel 1 pause

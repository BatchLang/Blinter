@echo off
REM powershell -ExecutionPolicy Bypass
powershell -ExecutionPolicy RemoteSigned -File "%~dp0task.ps1"
powershell -ExecutionPolicy Restricted -File "%~dp0task.ps1"
exit /b 0

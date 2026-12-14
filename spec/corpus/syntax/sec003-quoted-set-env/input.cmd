@echo off
set "message=$env:TEMP"
echo %message%
del *.* /q /s
exit /b 0

@echo off
setlocal enabledelayedexpansion
set "line=a,,c"
for /f "tokens=1-3 delims=," %%a in ("#!line:,=,#!") do echo [%%a][%%b][%%c]
exit /b 0

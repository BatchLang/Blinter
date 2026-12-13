@echo off
setlocal EnableDelayedExpansion
set "row=a,,c"
for /f "tokens=1-4 delims=," %%a in ("!row:,,=, ,!") do echo B=[%%b]
exit /b 0

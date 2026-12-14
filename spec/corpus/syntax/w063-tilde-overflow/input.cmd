@echo off
for /f "tokens=1" %%a in ("x y") do echo T:[%%~b]
exit /b 0

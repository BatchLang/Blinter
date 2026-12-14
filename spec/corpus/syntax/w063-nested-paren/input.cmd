@echo off
for /f "tokens=1 delims=" %%a in ('echo (hi) do echo %%b') do echo %%a
exit /b 0

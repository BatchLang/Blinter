@echo off
for /f "delims=" %%a in ("hello") do echo %%a `tick`
exit /b 0

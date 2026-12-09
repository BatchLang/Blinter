@echo off
for /f "usebackq delims=" %%a in (`echo hi 2^>nul`) do echo %%a
exit /b 0

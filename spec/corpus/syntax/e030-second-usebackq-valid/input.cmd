@echo off
for /f "usebackq" %%a in (`dir 2^>nul`) do echo %%a & for /f "usebackq" %%b in (`dir 2^>nul`) do echo %%b
exit /b 0

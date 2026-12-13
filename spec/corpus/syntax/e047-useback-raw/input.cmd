@echo off
for /f "useback" %%a in (`echo hi & echo ho`) do echo BAD:[%%a]
exit /b 0

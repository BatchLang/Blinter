@echo off
for /f "useback" %%a in (`echo hi ^& echo ho`) do echo GOT:[%%a]
exit /b 0

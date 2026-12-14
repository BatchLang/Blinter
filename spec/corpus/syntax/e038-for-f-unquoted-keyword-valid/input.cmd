@echo off
for /f tokens^=1 %%a in ("abc def") do echo %%a
for /f usebackq %%a in (`echo hi`) do echo %%a

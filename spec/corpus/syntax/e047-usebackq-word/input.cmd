@echo off
for /f %%a in ('echo usebackq & echo SAFE') do echo GOT %%a
exit /b 0

@echo off
for /f "delims=" %%a in ("hello") do echo ITEM:[%%a]
for /l %%a in (1,1,2) do echo ITEM:[%%a]
for /d %%a in (*) do echo ITEM:[%%a]
for /r %%a in (*.cmd) do echo ITEM:[%%a]
exit /b 0

@echo off
for /f "tokens=1,2 delims=," %%A in (data.csv) do echo %%A %other:,=,#%
exit /b 0

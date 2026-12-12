@echo off
for %%a in (FOO BAR) do set "%%~a=value"
echo %FOO%
echo %BAR%
exit /b 0

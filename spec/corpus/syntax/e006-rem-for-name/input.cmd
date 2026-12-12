@echo off
for %%a in (x) do set "%%~a="
rem for %%a in (NEVER_SET) do echo x
echo %NEVER_SET%
exit /b 0

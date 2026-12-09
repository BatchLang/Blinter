@echo off
for %%a in (a) do echo [%%a][%~n0]
for %%n in (a) do echo [%%n][%%n0]
exit /b 0

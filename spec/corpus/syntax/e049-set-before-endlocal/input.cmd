@echo off
setlocal EnableDelayedExpansion
set X=hello!& endlocal
echo [%X%]
exit /b 0

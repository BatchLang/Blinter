@echo off
if /I "a"=="b" if /I not "c"=="d" (
goto :done
)
echo STILL
:done
exit /b 0

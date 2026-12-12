@echo off
set /p "x=Input: "
if 1==1 (
    set "x=safe"
    echo %x%
)
exit /b 0

@echo off
set /p "x=Input: "
set "x=%x:~0%"
echo %x%
exit /b 0

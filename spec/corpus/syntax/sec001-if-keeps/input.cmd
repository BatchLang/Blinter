@echo off
set /p "x=Input: "
if exist missing.flag set "x=safe"
echo %x%
exit /b 0

@echo off
echo hello
findstr /n /c:"echo" "%~f0" >nul
exit /b 0

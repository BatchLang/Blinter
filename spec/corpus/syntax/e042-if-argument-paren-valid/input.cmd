@echo off
if 1 EQU 1 echo where (LicenseStatus='1') get Name
if 1==1 echo (hi) extra
if defined PROGRAMFILES(X86) echo 64bit
if exist "C:\Windows" (echo hi)
exit /b 0
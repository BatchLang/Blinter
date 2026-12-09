@echo off
setlocal
set "X=hello!"
setlocal enabledelayedexpansion
set "Y=hello^!"
set "Z=hello!Y!"
exit /b 0

@echo off
setlocal DisableDelayedExpansion
set "nul1=1>nul"
ver !nul1!
exit /b 0

@echo off
set price=9
for %%a in (
set price=1
echo %price%
) do echo ITEM-%%a
exit /b 0

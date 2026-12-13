@echo off
if 1==0 (
set /a n+=1)
:: comment (old version) that stays outside the block
echo AFTER
exit /b 0
@echo off
for /f "delims=" %%A in ("a)b") do echo ITEM:[%%A]
exit /b 0

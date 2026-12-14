@echo off
for /f "delims=" %%A in ("a(b)c") do echo ITEM:[%%A]
exit /b 0

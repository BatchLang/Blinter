@echo off
set name=abcdef
set /a n=%name:~08,1%
echo N:[%n%]
exit /b 0

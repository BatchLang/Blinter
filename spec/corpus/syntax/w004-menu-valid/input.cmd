@echo off
:menu
echo 1
echo 2
echo 3
echo 4
echo 5
if errorlevel 1 goto :failed
goto :menu
echo pad1
echo pad2
echo pad3
echo pad4
echo pad5
echo pad6
:failed
exit /b 1

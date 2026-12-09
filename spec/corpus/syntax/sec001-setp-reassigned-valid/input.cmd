@echo off
set /p ANS=Y or N:
set ANS=N
if %ANS%==Y echo yes
exit /b 0

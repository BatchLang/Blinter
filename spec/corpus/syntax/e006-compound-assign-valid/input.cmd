@echo off
set /a "mask&=7"
echo MASK:%mask%
set /a "width<<=1"
echo WIDTH:%width%
set /a "total=1,count&=2"
echo COUNT:%count%
exit /b 0

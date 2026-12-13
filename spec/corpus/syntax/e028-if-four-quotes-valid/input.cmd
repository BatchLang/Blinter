@echo off
for %%# in ("hello" "") do (
if not "%%#"=="""" echo KEEP:[%%#]
)
exit /b 0

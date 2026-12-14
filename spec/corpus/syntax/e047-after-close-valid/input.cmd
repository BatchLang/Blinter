@echo off
for /f %%a in ('echo hi) do echo BODY:[%%a] & echo TAIL'

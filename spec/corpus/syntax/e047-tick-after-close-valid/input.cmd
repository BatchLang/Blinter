@echo off
for /f "usebackq" %%a in (`echo hi) do echo BODY:[%%a] & echo TAIL`

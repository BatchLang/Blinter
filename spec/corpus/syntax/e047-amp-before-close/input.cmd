@echo off
for /f %%a in ('echo hi & echo x) do echo BODY:[%%a]'

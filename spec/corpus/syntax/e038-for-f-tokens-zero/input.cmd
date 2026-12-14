@echo off
for /f "tokens=0" %%a in ("abc def") do echo %%a
for /f "tokens=00" %%a in ("abc def") do echo %%a
for /f "tokens=0-2" %%a in ("a b c") do echo %%a
for /f "tokens=1,0" %%a in ("a b") do echo %%a
for /f "tokens=0*" %%a in ("a b") do echo %%a

@echo off
for /f "tokens=01" %%a in ("abc def") do echo %%a
for /f "tokens=10" %%a in ("a b c d e f g h i j") do echo %%a
for /f "tokens=1*" %%a in ("abc def") do echo %%a
for /f "tokens=1-02" %%a in ("abc def") do echo %%a

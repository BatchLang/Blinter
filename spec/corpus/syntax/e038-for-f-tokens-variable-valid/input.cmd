@echo off
set "_tok=2"
for /f "tokens=%_tok% delims=\" %%a in ("a\b\c") do echo %%a
exit /b 0
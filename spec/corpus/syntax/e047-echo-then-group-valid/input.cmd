@echo off
if 1==1 (
echo hello | find "h" && (echo inner)
)
exit /b 0
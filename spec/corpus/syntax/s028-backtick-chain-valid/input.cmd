@echo off
if 1==1 (echo a`b & echo c)
if 1==0 (echo a`b & echo c)
exit /b 0

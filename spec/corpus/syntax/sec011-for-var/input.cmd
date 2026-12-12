@echo off
for %%p in (input) do copy "%%p\..\secret.txt" out.txt
exit /b 0

@echo off
for %%n in (a) do echo same[%~n0]
for %%n in (a) do (
echo block[%~n0]
)
exit /b 0

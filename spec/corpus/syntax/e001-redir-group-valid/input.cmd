@echo off
> "%TEMP%\blinter-e001-redir.txt" (
echo INNER
)
echo AFTER
del "%TEMP%\blinter-e001-redir.txt"
exit /b 0

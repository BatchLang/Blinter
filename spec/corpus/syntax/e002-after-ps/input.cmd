@echo off
echo launcher
exit /b 0
:payload
Set-StrictMode -Version 2.0
if ($opt) {
    $name = 1
}
:batch_again
goto :missing

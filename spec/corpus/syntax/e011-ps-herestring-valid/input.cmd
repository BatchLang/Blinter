@echo off
setlocal EnableDelayedExpansion
goto :done
:payload:
$src = @'
if (!soapResponse) {
echo INNER
}
'@
:done
echo RAN
exit /b 0

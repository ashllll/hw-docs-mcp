@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0hw-doc.ps1" %*
exit /b %ERRORLEVEL%

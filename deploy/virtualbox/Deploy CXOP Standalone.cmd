@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy-pair.ps1" -Image "%~dp0CXOP-Laptop-unsigned.ova" -Interface "Wi-Fi" -Prefix "CXOP-Standalone" -Standalone
pause


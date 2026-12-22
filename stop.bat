@echo off
rem Stops the background studio (API on port 8000, web page on 3000).
rem The scheduled task starts it again at the next sign-in or within the hour.
powershell -NoProfile -Command "foreach ($p in 8000, 3000) { Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue } }"
echo Studio stopped.

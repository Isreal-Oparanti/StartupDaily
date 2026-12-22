@echo off
rem Opens the studio. Starts it in the background first if it isn't already running.
cd /d "%~dp0"
if not exist .env (echo No .env yet. Run setup.bat first. & pause & exit /b 1)
if not exist frontend\node_modules (echo Web packages missing. Run setup.bat first. & pause & exit /b 1)

echo Starting Startup Daily Studio (the first start builds the page, about a minute)...
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\ensure-running.ps1 || (echo Could not start. See data\logs. & pause & exit /b 1)

powershell -NoProfile -Command "for ($i=0; $i -lt 90; $i++) { try { (New-Object Net.Sockets.TcpClient).Connect('127.0.0.1', 3000); exit 0 } catch { Start-Sleep 1 } }; exit 1"
start "" http://127.0.0.1:3000/review

@echo off
rem One-time setup: Python and web packages, and a .env with a fresh access key.
cd /d "%~dp0"

echo Installing Python packages...
python -m pip install -r backend\requirements.txt || goto :fail

echo Installing web page packages...
pushd frontend
call npm install || (popd & goto :fail)
popd

if not exist .env (
  copy .env.example .env >nul
  python -c "import secrets,pathlib; p=pathlib.Path('.env'); p.write_text(p.read_text().replace('STUDIO_ACCESS_KEY=', 'STUDIO_ACCESS_KEY='+secrets.token_urlsafe(32), 1))"
  echo Created .env with a new access key.
)

echo Setting up the background start (Windows scheduled task)...
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-autostart.ps1

echo.
echo Setup done. Double-click start.bat to open the studio.
pause
exit /b 0

:fail
echo Setup failed. Scroll up for the error.
pause
exit /b 1

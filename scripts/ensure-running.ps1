# Starts the studio (API on 8000, web page on 3000) in the background if it isn't running.
# Safe to run any time: the Windows scheduled task "Startup Daily Studio" runs it at sign-in
# and every hour, so the daily autopilot and the review links keep working.
# Logs: <repo>\data\logs

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$logs = Join-Path $root "data\logs"
New-Item -ItemType Directory -Force $logs | Out-Null

function Test-Port([int]$port) {
    try { $c = New-Object Net.Sockets.TcpClient; $c.Connect("127.0.0.1", $port); $c.Close(); return $true }
    catch { return $false }
}

if (-not (Test-Path (Join-Path $root ".env"))) { throw "No .env yet. Run setup.bat first." }

if (-not (Test-Port 8000)) {
    $python = (Get-Command python).Source
    $env:PYTHONUTF8 = "1"   # titles with emoji must not crash the run (the hidden log is cp1252 otherwise)
    Start-Process -WindowStyle Hidden -FilePath $python `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000" `
        -WorkingDirectory (Join-Path $root "backend") `
        -RedirectStandardOutput (Join-Path $logs "api.log") -RedirectStandardError (Join-Path $logs "api-errors.log")
}

if (-not (Test-Port 3000)) {
    $web = Join-Path $root "frontend"
    $buildId = Join-Path $web ".next\BUILD_ID"
    # Rebuild the page when any of its source files changed since the last build.
    $folders = @("app", "components", "lib") | ForEach-Object { Join-Path $web $_ } | Where-Object { Test-Path $_ }
    $files = @(Get-ChildItem $folders -Recurse -File) +
        @(Get-ChildItem $web -File | Where-Object { $_.Name -in "package.json", "next.config.ts", "postcss.config.mjs", "tsconfig.json" })
    $newest = $files | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not (Test-Path $buildId) -or ($newest -and $newest.LastWriteTime -gt (Get-Item $buildId).LastWriteTime)) {
        $build = Start-Process -WindowStyle Hidden -Wait -PassThru -FilePath "cmd.exe" `
            -ArgumentList "/c", "npm run build > `"$logs\web-build.log`" 2>&1" -WorkingDirectory $web
        if ($build.ExitCode -ne 0) { throw "Web page build failed; see $logs\web-build.log" }
    }
    Start-Process -WindowStyle Hidden -FilePath "cmd.exe" `
        -ArgumentList "/c", "npm run start > `"$logs\web.log`" 2>&1" -WorkingDirectory $web
}

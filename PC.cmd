@echo off
cd /d "%~dp0"
curl.exe -fsS --max-time 2 http://127.0.0.1:8020/login >nul 2>nul
if errorlevel 1 (
  start "Reis" /min "%ComSpec%" /c Online.cmd
  timeout /t 3 /nobreak >nul
)
start "" "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" --user-data-dir="%LOCALAPPDATA%\ReisWebApp" --app=http://127.0.0.1:8020/


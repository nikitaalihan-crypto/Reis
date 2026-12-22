@echo off
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 goto python
py -3 app.py --port 8010 --db demo.sqlite3 --open-browser
if errorlevel 1 pause
exit /b
:python
where python >nul 2>nul
if errorlevel 1 goto missing
python app.py --port 8010 --db demo.sqlite3 --open-browser
if errorlevel 1 pause
exit /b
:missing
echo Python 3 is required. Install it from python.org and run start.cmd again.
pause

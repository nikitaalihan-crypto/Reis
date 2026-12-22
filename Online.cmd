@echo off
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 goto python
py -3 network.py
if errorlevel 1 pause
exit /b
:python
python network.py
if errorlevel 1 pause

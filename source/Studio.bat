@echo off
rem ShortsBot Studio - desktop app
cd /d "%~dp0"
set PYW=pythonw
where pythonw >nul 2>nul || set PYW="%LocalAppData%\Programs\Python\Python312\pythonw.exe"
start "" %PYW% studio\main.py

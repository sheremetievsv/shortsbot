@echo off
rem ShortsBot Automation - API for n8n / Make (keep this window open)
title ShortsBot Automation
cd /d "%~dp0"
set PY=python
where python >nul 2>nul || set PY="%LocalAppData%\Programs\Python\Python312\python.exe"
%PY% automation\main.py serve
pause

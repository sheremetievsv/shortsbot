@echo off
rem ShortsBot one-click installer for Windows 10/11.
rem Installs Python 3.12 and FFmpeg (via winget) if missing, then Python packages, then a desktop shortcut.
setlocal
cd /d "%~dp0"
echo.
echo === ShortsBot installer ===
echo.

where winget >nul 2>nul
if errorlevel 1 (
  echo [!] winget was not found. Install "App Installer" from the Microsoft Store, or install manually:
  echo     Python 3.10+  https://www.python.org/downloads/   ^(tick "Add python.exe to PATH"^)
  echo     FFmpeg        https://www.gyan.dev/ffmpeg/builds/   ^(add its bin folder to PATH^)
  goto :pip
)

where python >nul 2>nul
if errorlevel 1 (
  echo [1/4] Installing Python 3.12...
  winget install --id Python.Python.3.12 -e --silent --accept-package-agreements --accept-source-agreements
) else (
  echo [1/4] Python found.
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo [2/4] Installing FFmpeg...
  winget install --id Gyan.FFmpeg -e --silent --accept-package-agreements --accept-source-agreements
) else (
  echo [2/4] FFmpeg found.
)

rem refresh PATH for this window (new installs are not visible otherwise)
for /f "usebackq tokens=2,*" %%A in (`reg query "HKCU\Environment" /v Path 2^>nul`) do set "UP=%%B"
for /f "usebackq tokens=2,*" %%A in (`reg query "HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment" /v Path 2^>nul`) do set "MP=%%B"
set "PATH=%MP%;%UP%;%PATH%"

:pip
set PY=python
where python >nul 2>nul || set PY="%LocalAppData%\Programs\Python\Python312\python.exe"
echo [3/4] Installing Python packages (this can take a few minutes)...
%PY% -m pip install --upgrade pip >nul
%PY% -m pip install -r requirements.txt
if errorlevel 1 (
  echo [!] Package install failed. Check your internet connection and run install.bat again.
  pause
  exit /b 1
)

echo [4/4] Creating the desktop shortcut...
%PY% studio\main.py --shortcut

echo.
echo Done! Open "ShortsBot Studio" from the desktop.
echo If FFmpeg was just installed and Studio says it is missing, sign out and back in once.
pause

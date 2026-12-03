# Builds the standalone Windows app: dist\ShortsBot Studio\ShortsBot Studio.exe (+ ZIP for sharing).
# Needs Python 3.10+ and FFmpeg on THIS computer only; the result runs on any Windows 10/11 PC without them.
#   powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root

$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py -or $py -like "*WindowsApps*") { $py = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe" }
if (-not (Test-Path $py)) { throw "Python 3.10+ not found. Run install.bat first." }

# 1. Clean build environment (only what ShortsBot needs, so the app stays small)
$venv = Join-Path $root "build\venv"
if (-not (Test-Path "$venv\Scripts\python.exe")) { & $py -m venv $venv }
$vpy = "$venv\Scripts\python.exe"
& $vpy -m pip install --upgrade pip --quiet
& $vpy -m pip install -r requirements.txt pyinstaller --quiet
if ($LASTEXITCODE) { throw "pip install failed" }

# 2. Freeze Studio
$name = "ShortsBot Studio"
& $vpy -m PyInstaller --noconfirm --clean --windowed --name $name `
    --icon "$root\studio\icon.ico" `
    --add-data "$root\studio\ui;studio\ui" `
    --add-data "$root\studio\icon.ico;studio" `
    --paths $root `
    --collect-all faster_whisper --collect-all ctranslate2 `
    --collect-submodules shortsbot `
    --distpath "$root\dist" --workpath "$root\build\work" --specpath "$root\build" `
    "$root\studio\main.py"
if ($LASTEXITCODE) { throw "PyInstaller failed" }
$app = Join-Path $root "dist\$name"

# 3. Bundle FFmpeg next to the exe (dist\ShortsBot Studio\ffmpeg\)
$ff = (Get-Command ffmpeg -ErrorAction SilentlyContinue).Source
if (-not $ff -or (Get-Item $ff).Length -lt 1MB) {   # WinGet "Links" may be a tiny shim
    $ff = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue |
          Where-Object { $_.Length -gt 1MB } | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $ff) { throw "FFmpeg not found. Run install.bat first." }
$ffbin = Split-Path $ff
New-Item -ItemType Directory -Force "$app\ffmpeg" | Out-Null
Copy-Item "$ffbin\ffmpeg.exe", "$ffbin\ffprobe.exe" "$app\ffmpeg\" -Force
$lic = Join-Path (Split-Path $ffbin) "LICENSE"
if (Test-Path $lic) { Copy-Item $lic "$app\ffmpeg\LICENSE.txt" -Force }

# 4. Empty folders for the user's own videos + a short readme
foreach ($d in "loops", "banners", "presets") { New-Item -ItemType Directory -Force "$app\$d" | Out-Null }
@"
ShortsBot Studio - vertical 1080x1920 clip maker
================================================

Start:   double-click "ShortsBot Studio.exe"
         (tip: right-click it -> Pin to Start / Send to -> Desktop (create shortcut))

Nothing else to install: Python, FFmpeg and all libraries are included.
Keep the whole folder together - the .exe needs the _internal and ffmpeg folders next to it.

loops\     put your "satisfying" loop videos here (or add them from the app)
banners\   put your banner videos here
presets\   saved settings presets

Your clips, library and settings are stored in this folder too (output\, library\, data\, config.json).
Subtitles download a speech model (~250-500 MB) from the internet the first time they are used.
Windows 10/11 64-bit. The window uses Microsoft Edge WebView2 (built into Windows 11 and updated Windows 10).

FFmpeg (ffmpeg\ folder) is licensed under the GPL - see ffmpeg\LICENSE.txt - https://ffmpeg.org
Source code: https://github.com/sheremetievsv/shortsbot
"@ | Set-Content "$app\README.txt" -Encoding utf8

# 5. ZIP for sharing
$zip = Join-Path $root "dist\ShortsBot-Studio-win64.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Push-Location (Join-Path $root "dist")
tar -a -c -f $zip $name
Pop-Location
"{0:N0} MB  {1}" -f ((Get-Item $zip).Length / 1MB), $zip

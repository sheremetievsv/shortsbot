# Builds the standalone Windows app and puts it into the "ShortsBot Studio" folder next to source\:
#   ShortsBot Studio\ShortsBot Studio.exe  (+ _internal\, ffmpeg\)
# Your videos, clips and settings in that folder are never touched.
# Needs Python 3.10+ and FFmpeg on THIS computer only (run install.bat first).
#
#   powershell -ExecutionPolicy Bypass -File build.ps1          build + update the app folder
#   powershell -ExecutionPolicy Bypass -File build.ps1 -Zip     also make a clean ZIP to share (no personal files)
param([switch]$Zip)
$ErrorActionPreference = "Stop"
$src = $PSScriptRoot                                   # ...\source
$app = Join-Path (Split-Path $src) "ShortsBot Studio"  # ...\ShortsBot Studio
$work = Join-Path $env:LOCALAPPDATA "ShortsBot\build"  # temp files, kept out of the project
$name = "ShortsBot Studio"

if (Get-Process -Name $name -ErrorAction SilentlyContinue) { throw "Close ShortsBot Studio first." }

$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py -or $py -like "*WindowsApps*") { $py = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe" }
if (-not (Test-Path $py)) { throw "Python 3.10+ not found. Run install.bat first." }

# 1. Clean build environment (only what ShortsBot needs, so the app stays small)
$venv = Join-Path $work "venv"
if (-not (Test-Path "$venv\Scripts\python.exe")) { & $py -m venv $venv }
$vpy = "$venv\Scripts\python.exe"
& $vpy -m pip install --upgrade pip --quiet
& $vpy -m pip install -r "$src\requirements.txt" pyinstaller --quiet
if ($LASTEXITCODE) { throw "pip install failed" }

# 2. Freeze Studio
& $vpy -m PyInstaller --noconfirm --clean --windowed --name $name `
    --icon "$src\studio\icon.ico" `
    --add-data "$src\studio\ui;studio\ui" `
    --add-data "$src\studio\icon.ico;studio" `
    --paths $src `
    --collect-all faster_whisper --collect-all ctranslate2 `
    --collect-submodules shortsbot `
    --distpath "$work\dist" --workpath "$work\pyi" --specpath $work `
    "$src\studio\main.py"
if ($LASTEXITCODE) { throw "PyInstaller failed" }
$built = Join-Path $work "dist\$name"

# 3. FFmpeg (copied once from this PC)
$ff = (Get-Command ffmpeg -ErrorAction SilentlyContinue).Source
if (-not $ff -or (Get-Item $ff).Length -lt 1MB) {   # WinGet "Links" may be a tiny shim
    $ff = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue |
          Where-Object { $_.Length -gt 1MB } | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $ff) { throw "FFmpeg not found. Run install.bat first." }
$ffbin = Split-Path $ff
New-Item -ItemType Directory -Force "$built\ffmpeg" | Out-Null
Copy-Item "$ffbin\ffmpeg.exe", "$ffbin\ffprobe.exe" "$built\ffmpeg\" -Force
$lic = Join-Path (Split-Path $ffbin) "LICENSE"
if (Test-Path $lic) { Copy-Item $lic "$built\ffmpeg\LICENSE.txt" -Force }

foreach ($d in "loops", "banners", "presets") { New-Item -ItemType Directory -Force "$built\$d" | Out-Null }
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

Everything else is created automatically in this folder:
library\ (source videos)   output\ (finished clips)   data\ logs\ config.json (app data)

Subtitles download a speech model (~250-500 MB) from the internet the first time they are used.
Windows 10/11 64-bit. The window uses Microsoft Edge WebView2 (built into Windows 11 and updated Windows 10).

FFmpeg (ffmpeg\ folder) is licensed under the GPL - see ffmpeg\LICENSE.txt - https://ffmpeg.org
Source code: https://github.com/sheremetievsv/shortsbot
"@ | Set-Content "$built\README.txt" -Encoding utf8

# 4. Install into the app folder: replace only the program files, keep the user's data
New-Item -ItemType Directory -Force $app | Out-Null
foreach ($item in "_internal", "ffmpeg", "$name.exe", "README.txt") {
    $t = Join-Path $app $item
    if (Test-Path $t) { Remove-Item $t -Recurse -Force }
    Copy-Item (Join-Path $built $item) $t -Recurse
}
foreach ($d in "loops", "banners", "presets") { New-Item -ItemType Directory -Force "$app\$d" | Out-Null }
"App:  $app\$name.exe"

# 5. Optional ZIP to share: program + empty folders only, never your videos or settings
if ($Zip) {
    $out = Join-Path $work "ShortsBot-Studio-win64.zip"
    if (Test-Path $out) { Remove-Item $out -Force }
    Push-Location (Join-Path $work "dist")
    tar -a -c -f $out $name
    Pop-Location
    "ZIP:  $out  ({0:N0} MB)" -f ((Get-Item $out).Length / 1MB)
}

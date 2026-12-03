# Builds the portable Windows app into the "ShortsBot Studio" folder next to source\:
#   ShortsBot Studio\Start ShortsBot Studio.cmd   <- double-click
#   ShortsBot Studio\runtime\  official signed Python (python.org) + libraries
#   ShortsBot Studio\app\      ShortsBot code      ShortsBot Studio\ffmpeg\  FFmpeg
# It uses the signed python.org pythonw.exe instead of a custom .exe, so Windows Smart App Control allows it.
# Your videos, clips and settings in that folder are never touched.
# Needs Python 3.10+ (from python.org) and FFmpeg on THIS computer only (run install.bat first).
#
#   powershell -ExecutionPolicy Bypass -File build.ps1          build + update the app folder
#   powershell -ExecutionPolicy Bypass -File build.ps1 -Zip     also make a clean ZIP to share (no personal files)
param([switch]$Zip)
$ErrorActionPreference = "Stop"
$src = $PSScriptRoot                                   # ...\source
$app = Join-Path (Split-Path $src) "ShortsBot Studio"  # ...\ShortsBot Studio
$work = Join-Path $env:LOCALAPPDATA "ShortsBot\build"  # temp files, kept out of the project
$name = "ShortsBot Studio"
$stage = Join-Path $work "stage\$name"

$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py -or $py -like "*WindowsApps*") { $py = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe" }
if (-not (Test-Path $py)) { throw "Python 3.10+ not found. Run install.bat first." }
$base = (& $py -c "import sys; print(sys.base_prefix)").Trim()   # the python.org installation
if ((Get-AuthenticodeSignature "$base\pythonw.exe").Status -ne "Valid") { throw "Use the signed Python from python.org ($base\pythonw.exe is not signed)." }

# fresh staging folder (old PyInstaller leftovers removed)
foreach ($old in "stage", "dist", "pyi", "venv", "$name.spec") { $p = Join-Path $work $old; if (Test-Path $p) { Remove-Item $p -Recurse -Force } }
New-Item -ItemType Directory -Force $stage | Out-Null

# 1. runtime\ = the signed Python (without tests, IDLE, Tk, docs and the PC's own packages)
$rt = Join-Path $stage "runtime"
New-Item -ItemType Directory -Force $rt | Out-Null
Get-ChildItem $base -File | Where-Object { $_.Extension -in ".exe", ".dll", ".txt" -and $_.Name -notlike "*_d.*" } | Copy-Item -Destination $rt
robocopy "$base\DLLs" "$rt\DLLs" /E /NFL /NDL /NJH /NJS /XF "_tkinter.pyd" "tcl*.dll" "tk*.dll" "*_d.pyd" | Out-Null
robocopy "$base\Lib" "$rt\Lib" /E /NFL /NDL /NJH /NJS /XD "site-packages" "test" "tests" "idlelib" "tkinter" "turtledemo" "ensurepip" "__pycache__" | Out-Null
if ($LASTEXITCODE -ge 8) { throw "copying Python failed" }

# 2. libraries straight into runtime\Lib\site-packages (clean, only what ShortsBot needs)
& $py -m pip install --target "$rt\Lib\site-packages" -r "$src\requirements.txt" --no-warn-script-location --disable-pip-version-check --quiet
if ($LASTEXITCODE) { throw "pip install failed" }
$bin = Join-Path $rt "Lib\site-packages\bin"; if (Test-Path $bin) { Remove-Item $bin -Recurse -Force }
# keep paths short (Explorer can't unzip paths over 260 characters): drop caches and unused tool folders
Get-ChildItem $rt -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
foreach ($unused in "onnxruntime\tools", "onnxruntime\transformers", "onnxruntime\quantization") {
    $p = Join-Path $rt "Lib\site-packages\$unused"; if (Test-Path $p) { Remove-Item $p -Recurse -Force }
}
$longest = Get-ChildItem $stage -Recurse -File | ForEach-Object { $_.FullName.Length - $stage.Length } | Measure-Object -Maximum
"Longest path inside the app folder: $($longest.Maximum) characters"

# 3. app\ = ShortsBot code
foreach ($d in "shortsbot", "studio", "automation") {
    robocopy "$src\$d" "$stage\app\$d" /E /NFL /NDL /NJH /NJS /XD "__pycache__" /XF "config.json" "make_icon.py" | Out-Null
}
Copy-Item "$src\requirements.txt" "$stage\app\"

# 4. FFmpeg (copied once from this PC)
$ff = (Get-Command ffmpeg -ErrorAction SilentlyContinue).Source
if (-not $ff -or (Get-Item $ff).Length -lt 1MB) {   # WinGet "Links" may be a tiny shim
    $ff = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue |
          Where-Object { $_.Length -gt 1MB } | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $ff) { throw "FFmpeg not found. Run install.bat first." }
$ffbin = Split-Path $ff
New-Item -ItemType Directory -Force "$stage\ffmpeg" | Out-Null
Copy-Item "$ffbin\ffmpeg.exe", "$ffbin\ffprobe.exe" "$stage\ffmpeg\" -Force
$lic = Join-Path (Split-Path $ffbin) "LICENSE"
if (Test-Path $lic) { Copy-Item $lic "$stage\ffmpeg\LICENSE.txt" -Force }

# 5. launcher, empty user folders, readme
@"
@echo off
rem Starts ShortsBot Studio with the bundled (signed) Python. First start also creates a desktop shortcut.
start "" "%~dp0runtime\pythonw.exe" -E -s "%~dp0app\studio\main.py"
"@ | Set-Content "$stage\Start $name.cmd" -Encoding ascii
foreach ($d in "loops", "banners", "presets") { New-Item -ItemType Directory -Force "$stage\$d" | Out-Null }
@"
ShortsBot Studio - vertical 1080x1920 clip maker
================================================

Start:   double-click "Start ShortsBot Studio"
         The first start also puts a "ShortsBot Studio" shortcut on the desktop and in the Start menu.
         If Windows asks "Do you want to run this file?", click Run.

Nothing else to install: Python, FFmpeg and all libraries are included.
Keep the whole folder together. If you move it, start it once with "Start ShortsBot Studio" again.

loops\     put your "satisfying" loop videos here (or add them from the app)
banners\   put your banner videos here
presets\   saved settings presets

Everything else is created automatically in this folder:
library\ (source videos)   output\ (finished clips)   data\ logs\ config.json (app data)

runtime\ app\ ffmpeg\ are the program itself - don't change them.

Subtitles download a speech model (~250-500 MB) from the internet the first time they are used.
Windows 10/11 64-bit. The window uses Microsoft Edge WebView2 (built into Windows 11 and updated Windows 10).

Python (runtime\) is from python.org (PSF license). FFmpeg (ffmpeg\) is licensed under the GPL,
see ffmpeg\LICENSE.txt - https://ffmpeg.org
Source code: https://github.com/sheremetievsv/shortsbot
"@ | Set-Content "$stage\README.txt" -Encoding utf8

# 6. Install into the app folder: replace only the program, keep the user's data.
#    Also removes the old PyInstaller files (ShortsBot Studio.exe, _internal\) from earlier versions.
if (Get-Process pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$app\runtime\*" }) { throw "Close ShortsBot Studio first." }
if (Get-Process -Name $name -ErrorAction SilentlyContinue) { throw "Close ShortsBot Studio first." }
New-Item -ItemType Directory -Force $app | Out-Null
foreach ($item in "_internal", "$name.exe", "runtime", "app", "ffmpeg", "Start $name.cmd", "README.txt") {
    $t = Join-Path $app $item
    if (Test-Path $t) { Remove-Item $t -Recurse -Force }
}
foreach ($item in "runtime", "app", "ffmpeg", "Start $name.cmd", "README.txt") { Copy-Item (Join-Path $stage $item) (Join-Path $app $item) -Recurse }
foreach ($d in "loops", "banners", "presets") { New-Item -ItemType Directory -Force "$app\$d" | Out-Null }
"App:  $app\Start $name.cmd"

# 7. Optional ZIP to share: program + empty folders only, never your videos or settings
if ($Zip) {
    $out = Join-Path $work "ShortsBot-Studio-win64.zip"
    if (Test-Path $out) { Remove-Item $out -Force }
    Push-Location (Join-Path $work "stage")
    tar -a -c -f $out $name
    Pop-Location
    "ZIP:  $out  ({0:N0} MB)" -f ((Get-Item $out).Length / 1MB)
}

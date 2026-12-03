# ShortsBot — vertical 1080×1920 clips for TikTok / YouTube Shorts

Two separate programs on one shared engine (Python + FFmpeg). Everything runs locally and for free.

```
ShortsBot Studio\     the app (portable, with its own Python) + your videos, clips, presets and settings (not in git)
source\               the code (this repository): engine, desktop app, automation module, build script
```

| | **ShortsBot Studio** | **ShortsBot Automation** |
|---|---|---|
| For | editing by hand in a desktop window | n8n / Make pipelines with no human in the loop |
| Start | `Start ShortsBot Studio` (or the desktop shortcut it creates) | `source\Automation.bat` or `python source/automation/main.py serve` |
| Interface | desktop window (WebView2) | HTTP API + CLI |
| Settings | `ShortsBot Studio\config.json` (changed from the window) | `ShortsBot Studio\automation\config.json` |
| Files | `ShortsBot Studio\library`, `output`, `data` | `ShortsBot Studio\automation\…` |
| Shared | `ShortsBot Studio\loops`, `banners`, `presets` — a preset saved in Studio can be used by name from n8n | |
| Docs | this file | [source/automation/README.md](source/automation/README.md) |

The two apps don't interfere and can run at the same time: each has its own queue, clips and cleanup.

## Features
- **Two modes:** cut a long video into N-second segments, or process a ready-made short clip.
- **Layouts:** video + “satisfying” loop video below; webcam + gameplay for streams (mark where the webcam is);
  plain vertical with a blurred background.
- **Banner** in the middle of the clip: the video and loop pause while it plays, audio stays in sync;
  green-screen (chroma key) removal with an eyedropper.
- **Subtitles** from speech (faster-whisper, offline), TikTok style with word highlighting, plus `.srt`.
- **Uniqueness:** small random zoom/color/speed/pitch changes and stripped metadata for every clip.
- **Download by link** (YouTube, TikTok, Instagram via yt-dlp).
- **Export:** select clips → ZIP archive or copy to a folder.
- **Cleanup:** see what takes space, delete in one click (to the Recycle Bin by default).

## Download the ready-made app (no Python needed)

1. Go to **[Releases](https://github.com/sheremetievsv/shortsbot/releases/latest)** and download
   `ShortsBot-Studio-win64.zip`.
2. Unzip it anywhere (e.g. Documents) — keep the whole folder together.
3. Double-click **`Start ShortsBot Studio`**. Python, FFmpeg and all libraries are included.
   The first start also adds a **ShortsBot Studio** shortcut to the desktop and Start menu.
   If Windows asks *“Do you want to run this file?”*, click **Run**.

Your clips and settings are saved inside that folder. Windows 10/11 64-bit.

Why a launcher and not an .exe: Windows 11 **Smart App Control** blocks unsigned .exe files that few people have
downloaded. The app runs on the official, signed Python from python.org (included), which Windows allows.

### Build the app yourself
On a PC with Python and FFmpeg (run `source\install.bat` first):
```powershell
powershell -ExecutionPolicy Bypass -File source\build.ps1
```
It puts the portable app (`runtime\`, `app\`, `ffmpeg\`, `Start ShortsBot Studio.cmd`) into the
`ShortsBot Studio\` folder next to `source\` (your videos and clips there are kept). Temporary build files go to `%LOCALAPPDATA%\ShortsBot\build`. Add `-Zip` to also get a clean
`ShortsBot-Studio-win64.zip` to share (program only, no personal files).

## Installation from source (any Windows 10/11 PC)

1. Download the project: **Code → Download ZIP** on GitHub and unzip it, or:
   ```powershell
   git clone <this repository URL>
   ```
2. Double-click **`source\install.bat`**. It installs whatever is missing:
   - Python 3.12 and FFmpeg (via `winget`, built into Windows 10/11),
   - Python packages from `requirements.txt` (pywebview, yt-dlp, faster-whisper),
   - a “ShortsBot Studio” shortcut on the desktop and in the Start menu.
3. Open **ShortsBot Studio** from the desktop.

If something is still missing, Studio shows a message saying exactly what and asks you to run `install.bat`.
Studio's window uses Microsoft Edge WebView2, which comes with Windows 11 and up-to-date Windows 10.

Manual install instead of `install.bat`: Python 3.10+ (tick “Add python.exe to PATH”), FFmpeg in PATH, then
```powershell
python -m pip install -r source/requirements.txt
```
```powershell
python source/studio/main.py --shortcut
```

Subtitles download a speech model (~250–500 MB) the first time they are used. Video files are not part of
the repository: put your loop videos in `ShortsBot Studio\loops` and banners in `ShortsBot Studio\banners`
(or add them from the app). Running from source uses the same `ShortsBot Studio\` folder as the portable app.

---

## ShortsBot Studio

Open the **ShortsBot Studio** shortcut. Opening it again just brings the existing window to the front.

Left menu (shortcuts `Ctrl+1…4`):

### 🎬 Create
1. **Videos.** “Choose videos on your computer” opens the Windows file dialog; files are used where they are,
   without copying. Files dragged into the window are copied to `library/`. You can also paste a link and press
   “Download”. The folder list shows the library, `input/…` or any other folder (“Browse…”).
   Click a row to select a video, ▶ to preview, 🗑 to delete it from the library.
2. **Selected for editing.** Per video: title, mode, layout, banner, loop, subtitles and custom webcam marking.
   Shows how many clips you'll get.
3. **Settings.** Mode, layout with a live preview, loop video, banner (with chroma key), subtitles, uniqueness,
   quality. “💾 Preset” saves the set under a name, “✔ Set as default” opens Studio with it next time.

**Webcam + gameplay.** “🎯 Mark webcam and gameplay” → draw a box around the webcam, then the game
(“gameplay = whole frame” for the full frame). “Whole, attached to the webcam” stacks the webcam and the full
horizontal game in the center with a blurred background above and below. Keep a preset per streamer.

### ⏳ Queue
Progress of every job, cancel / retry. “clips →” shows the clips of one job. When a job finishes, a notification
with an “Open clips” button pops up. “Clear finished” removes jobs that have no clips left (files are untouched).

### 🎞 Clips — download as an archive
- Hover a clip and tick its box; `Shift`+click selects a range, `Ctrl+A` all, `Esc` clears.
- The bottom bar appears:
  - **🗜 Download ZIP** — choose where to save it (optionally with `.srt` subtitles). Afterwards Studio offers to
    delete the exported clips to free space.
  - **📤 To folder…** — just copy the clips into a folder.
  - **🗑 Delete** — delete the selected clips.
- Filter Ready / Published / All and search by name.

### 🧹 Storage — easy cleanup
How much space each part takes and how much is free on the disk, plus one-click actions:

| What | Action |
|---|---|
| Finished clips | delete published · delete older than N days · delete all |
| Source library | delete videos older than N days |
| Cache (previews, transcripts, temp files) | clear — safe, recreated when needed |
| Processed sources | delete `input/_done`, `input/_failed` |
| History and archives | clear job history · delete temporary ZIPs and logs |

**“Delete to Recycle Bin”** is on by default: deleted clips and videos can be restored from the Windows
Recycle Bin. Cache, ZIPs and logs are deleted right away. Loops, banners and presets are never touched.

---

## ShortsBot Automation (n8n / Make)

A separate headless module: HTTP API with an API key, queue, signed webhooks, scheduled auto-cleanup.
Full guide with n8n and Make recipes: **[source/automation/README.md](source/automation/README.md)**.

```powershell
python source/automation/main.py key
```
```powershell
python source/automation/main.py serve
```

---

## Project layout
```
ShortsBot Studio\          app folder (created by build.ps1 / on first run, not in git)
  Start ShortsBot Studio.cmd  starts the app (runtime\ = signed Python, app\ = code, ffmpeg\)
  loops\ banners\ presets\ your loop videos, banners and saved presets
  library\ output\         source videos and finished clips
  data\ logs\ config.json  app data
  automation\              Automation module: config.json (API key), input\ output\ data\ logs\
source\
  shortsbot\               engine: FFmpeg editing, subtitles, SQLite queue, HTTP server, cleanup, ZIP
  studio\                  desktop app (main.py, ui\, icon.ico)
  automation\              n8n / Make module (main.py, config.example.json, README.md)
  install.bat              installs Python, FFmpeg and packages (to run from source)
  build.ps1                builds the portable app into the app folder (-Zip for a shareable ZIP)
  Studio.bat Automation.bat
```

## Editing settings (both apps)

| Key | Meaning |
|---|---|
| `mode` | `cut` (segments) or `short` (ready-made clip) |
| `cut.segment_seconds` | segment length; `min_last_segment` + `merge_short_last`: merge or drop a short leftover; `start_offset`, `end_trim`, `max_segments` |
| `short.max_duration` | trim a ready clip to N seconds (0 = no trim) |
| `layout.type` | `stacked` (video + loop), `facecam` (webcam + gameplay), `vertical` |
| `layout.facecam` | `cam`, `game` — areas as fractions of the frame; `cam_ratio`, `cam_position`, `cam_fit`, `game_fit` (`blur` = attached + blurred background) |
| `loop_video` | `selection` random/sequential/fixed, `file`, `files`, `random_start` |
| `banner` | `enabled`, `selection`, `file`, `at` (`"50%"`, seconds, `-5`), `mode` overlay/fullscreen, audio, `chroma` |
| `subtitles` | `enabled`, `language`, `model`, font, colors, position, `save_srt` |
| `uniqueness.*` | ranges of small random changes (zoom, color, noise, speed, pitch, CRF), `strip_metadata` |
| `video.codec` | `libx264` (CPU) or `h264_nvenc` (NVIDIA GPU) |
| `storage.use_recycle_bin` | delete to the Recycle Bin (Studio: yes, Automation: no) |
| `retention.*` | scheduled auto-cleanup (used by Automation) |

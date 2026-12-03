#!/usr/bin/env python3
r"""ShortsBot Studio - desktop app for cutting vertical clips (WebView2 window via pywebview).

Portable app:  "Start ShortsBot Studio.cmd"  (runtime\pythonw.exe app\studio\main.py)
From source:   pythonw source/studio/main.py   (or source\Studio.bat)
Shortcut:      main.py --shortcut      Self-check: main.py --selftest [video]
"""
import ctypes
import logging
import os
import secrets
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from shortsbot import __version__, server  # noqa: E402
from shortsbot.config import PORTABLE, ROOT, load_config, locate_tools, resolve  # noqa: E402

CONFIG_PATH = ROOT / "config.json"  # app folder ("ShortsBot Studio"), shared by the portable app and source runs

ICON = HERE / "icon.ico"
TITLE = "ShortsBot Studio"
APP_ID = "ShortsBot.Studio.1"
VIDEO_TYPES = ("Video files (*.mp4;*.mov;*.mkv;*.webm;*.avi;*.m4v)", "All files (*.*)")


def message_box(text, title=TITLE):
    if os.name == "nt":
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)  # MB_ICONERROR
    else:
        print(f"{title}: {text}", file=sys.stderr)


def check_requirements(cfg):
    """A clear message instead of a silent crash when something is missing."""
    problems = []
    if sys.version_info < (3, 10):
        problems.append(f"Python 3.10 or newer is required (found {sys.version.split()[0]}).")
    try:
        import webview  # noqa: F401
    except ImportError:
        problems.append("The 'pywebview' package is missing.")
    missing = locate_tools(cfg)
    if missing:
        problems.append("FFmpeg was not found (" + ", ".join(missing) + ").")
    if not problems:
        return True
    fix = ("The ShortsBot Studio folder is incomplete. Extract the downloaded ZIP again "
           "(the whole folder) and start it with 'Start ShortsBot Studio'." if PORTABLE else
           "Run source\\install.bat to install everything automatically, then open Studio again.")
    message_box("ShortsBot Studio can't start:\n\n- " + "\n- ".join(problems) + "\n\n" + fix)
    return False


def unblock_bundle():
    """Files unzipped with Explorer from a downloaded ZIP carry the "downloaded from the internet" mark
    (Zone.Identifier stream). .NET Framework refuses to load such DLLs, which breaks the window
    ("Failed to resolve Python.Runtime.Loader.Initialize"). Remove the mark from our own files."""
    if not PORTABLE or os.name != "nt":
        return
    for base in (ROOT / "runtime", ROOT / "app", ROOT / "ffmpeg"):
        for dirpath, _dirs, files in os.walk(base):
            for name in files:
                try:
                    os.remove(os.path.join(dirpath, name) + ":Zone.Identifier")
                except OSError:
                    pass  # no mark (normal) or read-only folder


def setup_logging(cfg):
    logs = resolve(cfg["paths"]["logs"])
    logs.mkdir(parents=True, exist_ok=True)
    handlers = [logging.FileHandler(logs / "studio.log", encoding="utf-8")]
    if sys.stderr and "pythonw" not in Path(sys.executable).name.lower():
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=handlers)
    for noisy in ("pywebview", "httpx", "huggingface_hub", "faster_whisper"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ---------------------------------------------------------------- Windows helpers
def single_instance():
    """True — мы первый экземпляр. Иначе показываем уже открытое окно."""
    if os.name != "nt":
        return True
    k32 = ctypes.windll.kernel32
    single_instance.handle = k32.CreateMutexW(None, False, "Local\\ShortsBotStudio")
    if k32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        u32 = ctypes.windll.user32
        hwnd = u32.FindWindowW(None, TITLE)
        if hwnd:
            u32.ShowWindow(hwnd, 9)  # SW_RESTORE
            u32.SetForegroundWindow(hwnd)
        return False
    return True


def set_app_id():
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:  # noqa: BLE001
            pass


def apply_icon():
    """Иконка окна и панели задач (WM_SETICON)."""
    if os.name != "nt" or not ICON.exists():
        return
    u32 = ctypes.windll.user32
    u32.LoadImageW.restype = ctypes.c_void_p
    u32.FindWindowW.restype = ctypes.c_void_p
    u32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    hwnd = u32.FindWindowW(None, TITLE)
    if not hwnd:
        return
    try:  # тёмный заголовок окна (Windows 10 20H1+ / 11)
        on = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 20, ctypes.byref(on), 4)
        u32.SetWindowPos(ctypes.c_void_p(hwnd), None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
    except Exception:  # noqa: BLE001
        pass
    for which, size in ((1, 256), (0, 32)):  # ICON_BIG, ICON_SMALL
        h = u32.LoadImageW(None, str(ICON), 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
        if h:
            u32.SendMessageW(hwnd, 0x80, which, h)  # WM_SETICON


def create_shortcut():
    """Desktop + Start menu shortcut: signed pythonw.exe running this script, with the ShortsBot icon."""
    target = Path(sys.executable).with_name("pythonw.exe")
    if not target.exists():
        target = Path(sys.executable)
    q = lambda p: str(p).replace("'", "''")  # noqa: E731  PowerShell single-quote escaping
    args = f'-E -s "{HERE / "main.py"}"'
    ps = f"""
$ws = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {{
  $s = $ws.CreateShortcut((Join-Path $dir '{TITLE}.lnk'))
  $s.TargetPath = '{q(target)}'
  $s.Arguments = '{q(args)}'
  $s.WorkingDirectory = '{q(ROOT)}'
  $s.IconLocation = '{q(ICON)},0'
  $s.Description = 'ShortsBot Studio - vertical clip maker'
  $s.Save()
  Write-Output (Join-Path $dir '{TITLE}.lnk')
}}
"""
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    print(r.stdout.strip() or r.stderr.strip())
    return r.returncode == 0


def ensure_shortcut():
    """Portable app: create the shortcuts on first start, and again if the folder was moved."""
    if not PORTABLE or os.name != "nt":
        return
    flag = resolve("data") / "shortcut.txt"
    here = str(HERE)
    try:
        if flag.read_text(encoding="utf-8") == here:
            return
    except OSError:
        pass
    if create_shortcut():
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(here, encoding="utf-8")


# ---------------------------------------------------------------- API для JS (window.pywebview.api)
class Api:
    def __init__(self):
        self._window = None  # private: pywebview must not expose/walk the native window

    def _dlg(self, kind, **kw):
        import webview
        return self._window.create_file_dialog(kind, **kw)

    def pick_videos(self):
        import webview
        r = self._dlg(webview.FileDialog.OPEN, allow_multiple=True, file_types=VIDEO_TYPES)
        return list(r or [])

    def pick_folder(self):
        import webview
        r = self._dlg(webview.FileDialog.FOLDER)
        return (r or [None])[0]

    def save_zip(self, default_name="clips.zip"):
        import webview
        r = self._dlg(webview.FileDialog.SAVE, save_filename=default_name,
                      file_types=("ZIP archive (*.zip)",))
        if not r:
            return None
        path = r if isinstance(r, str) else r[0]
        return path if path.lower().endswith(".zip") else path + ".zip"

    def export_files(self, paths, folder, include_srt=True):
        """Скопировать клипы (и .srt) в выбранную папку. Возвращает число файлов."""
        import shutil
        dst = Path(folder)
        dst.mkdir(parents=True, exist_ok=True)
        n = 0
        for raw in paths or []:
            src = Path(raw)
            for f in [src] + ([src.with_suffix(".srt")] if include_srt else []):
                if not f.is_file():
                    continue
                target = dst / f.name
                k = 2
                while target.exists():
                    target = dst / f"{f.stem}_{k}{f.suffix}"
                    k += 1
                shutil.copy2(f, target)
                n += 1
        return n

    def open_path(self, path):
        p = Path(path)
        if p.is_file():
            subprocess.Popen(["explorer", "/select,", str(p)])  # noqa: S603,S607
        elif p.exists():
            os.startfile(str(p))  # noqa: S606
        return True

    def version(self):
        return __version__


def selftest(args):
    """Check the bundled tools/libraries (for the standalone build). Writes logs/selftest.json.
    Optional: a video path -> also edits one clip with subtitles end to end."""
    import importlib
    import json
    cfg = load_config(CONFIG_PATH)
    res = {"portable": PORTABLE, "python": sys.executable, "root": str(ROOT), "missing_tools": locate_tools(cfg)}
    for tool in ("ffmpeg", "ffprobe"):
        try:
            res[tool] = subprocess.run([cfg["ffmpeg"][tool], "-version"], capture_output=True, text=True,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                       ).stdout.splitlines()[0]
        except (OSError, IndexError) as e:
            res[tool] = f"ERROR {e}"
    for mod in ("webview", "faster_whisper", "ctranslate2", "av", "onnxruntime", "yt_dlp", "numpy"):
        try:
            importlib.import_module(mod)
            res[mod] = "ok"
        except Exception as e:  # noqa: BLE001
            res[mod] = f"ERROR {e!r}"
    if args:
        from shortsbot import pipeline
        from shortsbot.db import DB
        db = DB(cfg)
        req = pipeline.normalize_request(cfg, {"input": args[0], "mode": "short", "layout": "vertical",
                                               "banner": False, "subtitles": True, "max_duration": 15})
        src = pipeline.resolve_input(cfg, req["input"])
        jid = db.create_job(req["mode"], src, req["overrides"], req["meta"], status="processing")
        job = pipeline.run_job(cfg, db, db.get_job(jid))
        res["job"] = {"status": job.get("status"), "error": job.get("error"),
                      "clips": [c.get("file_name") for c in job.get("clips", [])]}
    out = resolve(cfg["paths"]["logs"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "selftest.json").write_text(json.dumps(res, indent=2, default=str), encoding="utf-8")
    return 0


def main():
    unblock_bundle()  # before anything loads .NET (pywebview)
    if "--shortcut" in sys.argv:
        return 0 if create_shortcut() else 1
    if "--selftest" in sys.argv:
        return selftest(sys.argv[sys.argv.index("--selftest") + 1:])
    if not single_instance():
        return None
    set_app_id()
    cfg = load_config(CONFIG_PATH)  # файла может не быть (новая установка) — тогда настройки по умолчанию
    if not check_requirements(cfg):
        return 1
    key = secrets.token_urlsafe(18)  # ключ на сессию: API доступно только этому окну
    cfg["server"].update(host="127.0.0.1", api_key=key, public_base_url="")
    cfg["queue"]["auto_scan_seconds"] = 0
    setup_logging(cfg)
    threading.Thread(target=ensure_shortcut, daemon=True).start()
    app = server.app_spec("studio", CONFIG_PATH, ui_file=HERE / "ui" / "index.html", local=True,
                          auto_scan=False, retention=False)
    httpd, stop, url = server.start(cfg, app, port=0)  # свободный порт, не мешает Automation (8787)
    logging.info("Studio %s on %s", __version__, url)

    import webview
    api = Api()
    win = webview.create_window(TITLE, f"{url}/?key={key}", js_api=api, width=1440, height=920,
                                min_size=(1080, 680), background_color="#0e1016",
                                text_select=False)
    api._window = win
    win.events.shown += lambda: threading.Timer(0.3, apply_icon).start()
    storage_dir = resolve("data/webview")
    try:
        webview.start(gui="edgechromium", private_mode=False, storage_path=str(storage_dir),
                      debug="--debug" in sys.argv)
    except Exception as e:  # noqa: BLE001
        logging.exception("window failed to start")
        hint = ("Windows blocked the app's files because they came from the internet.\n\n"
                "Fix: right-click the downloaded ZIP > Properties > tick 'Unblock' > OK, "
                "then extract it again (to a normal folder such as Documents)."
                if "Python.Runtime" in str(e) or "clr" in str(e).lower() else
                "Make sure Microsoft Edge WebView2 Runtime is installed:\n"
                "https://developer.microsoft.com/microsoft-edge/webview2/")
        message_box(f"ShortsBot Studio couldn't open its window.\n\n{hint}\n\nDetails: {e}")
        return 1
    finally:
        stop.set()
        httpd.shutdown()
    return None


if __name__ == "__main__":
    sys.exit(main() or 0)

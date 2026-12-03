"""Скачивание видео по ссылке в локальную папку: прямые ссылки (urllib) и YouTube/TikTok/... (yt-dlp, если установлен)."""
import importlib.util
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

_lock = threading.Lock()
TASKS = {}
DIRECT = re.compile(r"\.(mp4|mov|mkv|webm|m4v|avi)$", re.I)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def ytdlp_cmd():
    """"api" = yt_dlp is importable (works in the standalone .exe too), or a yt-dlp executable command."""
    if importlib.util.find_spec("yt_dlp"):
        return "api"
    exe = shutil.which("yt-dlp")
    return [exe] if exe else None


def list_tasks():
    with _lock:
        return sorted((dict(t) for t in TASKS.values()), key=lambda t: -t["started"])


def start(cfg, url, dest):
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        raise ValueError("The link must start with http:// or https://")
    t = {"id": uuid.uuid4().hex[:8], "url": url, "status": "downloading", "progress": 0.0,
         "file": None, "name": None, "error": None, "started": time.time()}
    with _lock:
        TASKS[t["id"]] = t
    threading.Thread(target=_run, args=(cfg, url, Path(dest), t), daemon=True).start()
    return dict(t)


def fetch(cfg, url, dest):
    """Синхронно скачать (прямая ссылка или YouTube/TikTok/... через yt-dlp). Возвращает Path."""
    t = {"id": "sync", "progress": 0.0}
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    path = urllib.parse.urlparse(url).path
    yt = ytdlp_cmd()
    if DIRECT.search(path) or not yt:
        return _direct(url, dest, t, need_video=not DIRECT.search(path))
    return _ytdlp(yt, cfg, url, dest, t)


def _set(t, **kw):
    with _lock:
        t.update(kw)


def _run(cfg, url, dest, t):
    try:
        dest.mkdir(parents=True, exist_ok=True)
        path = urllib.parse.urlparse(url).path
        yt = ytdlp_cmd()
        if DIRECT.search(path) or not yt:
            f = _direct(url, dest, t, need_video=not DIRECT.search(path))
        else:
            f = _ytdlp(yt, cfg, url, dest, t)
        _set(t, status="done", progress=100.0, file=str(f), name=f.name)
    except Exception as e:  # noqa: BLE001
        _set(t, status="error", error=str(e)[:500])


def _direct(url, dest, t, need_video):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 shortsbot"})
    with urllib.request.urlopen(req, timeout=60) as r:
        ctype = (r.headers.get("Content-Type") or "").lower()
        if need_video and not (ctype.startswith("video/") or "octet-stream" in ctype):
            raise RuntimeError("This is not a direct video file link. For YouTube/TikTok/Instagram "
                               "links install yt-dlp (see README).")
        total = int(r.headers.get("Content-Length") or 0)
        stem = re.sub(r"[^\w\-]+", "_", Path(urllib.parse.urlparse(url).path).stem,
                      flags=re.ASCII).strip("_")[:60] or "video"
        ext = Path(urllib.parse.urlparse(url).path).suffix.lower() or ".mp4"
        f = dest / f"{stem}{ext}"
        if f.exists():
            f = dest / f"{stem}_{uuid.uuid4().hex[:4]}{ext}"
        part = f.with_name(f.name + ".part")
        done = 0
        with open(part, "wb") as out:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if total:
                    _set(t, progress=round(done * 100 / total, 1))
    part.replace(f)
    return f


def _ytdlp_api(cfg, url, dest, t):
    from yt_dlp import YoutubeDL

    def hook(d):
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                _set(t, progress=min(99.0, round(d.get("downloaded_bytes", 0) * 100 / total, 1)))

    class _Log:  # keep the last errors for the message, stay quiet otherwise
        tail = []
        def debug(self, msg): pass
        def info(self, msg): pass
        def warning(self, msg): pass
        def error(self, msg): self.tail = (self.tail + [str(msg)])[-3:]

    log = _Log()
    opts = {"format": "bv*[ext=mp4][height<=1920]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
            "merge_output_format": "mp4", "noplaylist": True, "restrictfilenames": True,
            "outtmpl": str(dest / "%(title).70s_[%(id)s].%(ext)s"),
            "progress_hooks": [hook], "logger": log, "quiet": True, "no_warnings": True,
            "noprogress": True}
    ff = shutil.which(cfg["ffmpeg"]["ffmpeg"])
    if ff:
        opts["ffmpeg_location"] = str(Path(ff).parent)
    try:
        with YoutubeDL(opts) as y:
            info = y.extract_info(url, download=True)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError("yt-dlp: " + (" | ".join(log.tail) or str(e))) from e
    for d in (info or {}).get("requested_downloads") or []:
        if d.get("filepath") and Path(d["filepath"]).exists():
            return Path(d["filepath"])
    raise RuntimeError("yt-dlp: the downloaded file was not found")


def _ytdlp(yt, cfg, url, dest, t):
    if yt == "api":
        return _ytdlp_api(cfg, url, dest, t)
    ff = shutil.which(cfg["ffmpeg"]["ffmpeg"])
    cmd = yt + ["--no-playlist", "--newline", "--progress", "--restrict-filenames",
                "-f", "bv*[ext=mp4][height<=1920]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
                "--merge-output-format", "mp4",
                "-o", str(dest / "%(title).70s_[%(id)s].%(ext)s"),
                "--print", "after_move:filepath"]
    if ff:
        cmd += ["--ffmpeg-location", str(Path(ff).parent)]
    cmd.append(url)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
    last, tail = None, []
    for line in p.stdout:
        line = line.strip()
        m = re.search(r"\[download\]\s+([\d.]+)%", line)
        if m:
            _set(t, progress=min(99.0, float(m.group(1))))
        elif line and Path(line).suffix and Path(line).exists():
            last = Path(line)
        if line:
            tail = (tail + [line])[-5:]
    p.wait()
    if p.returncode != 0 or not last:
        raise RuntimeError("yt-dlp: " + " | ".join(tail))
    return last

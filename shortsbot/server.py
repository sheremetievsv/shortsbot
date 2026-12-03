"""HTTP-сервер движка (только stdlib). Его используют оба приложения:

* Studio      — настольное приложение (окно pywebview), полный набор, включая доступ к локальным файлам;
* Automation  — headless API для n8n / Make: очередь, вебхуки, автоочистка, без доступа к произвольным путям.

Различия задаются словарём app (см. AppSpec ниже).
"""
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, downloader, media, pipeline, storage, subtitles
from .config import deep_merge, resolve, save_config
from .db import DB

log = logging.getLogger("shortsbot")
SETTINGS_SECTIONS = ("mode", "cut", "short", "layout", "loop_video", "banner", "subtitles",
                     "uniqueness", "video", "retention", "storage", "notify")
_probe_cache = {}


def app_spec(name, config_path, ui_file=None, local=False, auto_scan=True, retention=False):
    """name: studio|automation; local: разрешить эндпоинты, работающие с любыми локальными путями."""
    return {"name": name, "config_path": Path(config_path), "ui_file": ui_file and Path(ui_file),
            "local": local, "auto_scan": auto_scan, "retention": retention}


# ---------------------------------------------------------------- фоновые потоки
def worker_loop(cfg, db, stop):
    while not stop.is_set():
        job = db.claim_next_job()
        if not job:
            stop.wait(2)
            continue
        log.info("start job %s (%s) %s", job["id"], job["mode"], job["input"])
        r = pipeline.run_job(cfg, db, job)
        log.info("job %s -> %s, clips=%d, %.1fs", job["id"], r["status"], len(r["clips"]),
                 r["elapsed_seconds"])


def scanner_loop(cfg, db, stop):
    while not stop.is_set():
        every = float(cfg["queue"].get("auto_scan_seconds") or 0)
        if every > 0:
            try:
                new = pipeline.scan_input(cfg, db)
                if new:
                    log.info("scan: queued %s", new)
            except Exception:  # noqa: BLE001
                log.exception("scan failed")
        stop.wait(every if every > 0 else 10)


def retention_loop(cfg, db, stop):
    stop.wait(20)
    while not stop.is_set():
        try:
            r = storage.retention_run(cfg, db)
            if r["files"] or r["jobs_removed"]:
                log.info("retention: %s", r)
        except Exception:  # noqa: BLE001
            log.exception("retention failed")
        stop.wait(max(5.0, float(cfg["retention"].get("check_every_minutes") or 60)) * 60)


def probe_cached(cfg, f):
    st = f.stat()
    key = (str(f), st.st_mtime, st.st_size)
    if key not in _probe_cache:
        try:
            _probe_cache[key] = media.probe(cfg, f)
        except Exception:  # noqa: BLE001
            _probe_cache[key] = None
    return _probe_cache[key]


def file_info(cfg, f, probe=True):
    st = f.stat()
    d = {"name": f.name, "path": str(f), "size": st.st_size, "mtime": st.st_mtime}
    if probe:
        info = probe_cached(cfg, f)
        if info:
            d.update(duration=round(info["duration"], 2), width=info["width"],
                     height=info["height"], has_audio=info["has_audio"])
    return d


def make_handler(cfg, db, app):
    archives = {}  # имя -> путь (готовые ZIP для скачивания)

    class H(BaseHTTPRequestHandler):
        server_version = f"shortsbot-{app['name']}/" + __version__

        def log_message(self, fmt, *args):
            log.debug("%s - %s", self.address_string(), fmt % args)

        # ------------- helpers
        def _send(self, code, obj):
            data = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n == 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8-sig"))

        def _auth(self, qs, parts):
            key = cfg["server"].get("api_key") or ""
            if not key or parts in ([], ["ui"], ["health"]) or (parts and parts[0] == "static"):
                return True
            if (self.headers.get("X-API-Key") == key or qs.get("key", [""])[0] == key
                    or self.headers.get("Authorization") == f"Bearer {key}"
                    or f"sbkey={key}" in (self.headers.get("Cookie") or "")):
                return True
            self._send(401, {"error": "unauthorized: X-API-Key header required"})
            return False

        def _route(self, method):
            u = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(u.query)
            parts = [urllib.parse.unquote(p) for p in u.path.strip("/").split("/") if p]
            if not self._auth(qs, parts):
                return
            try:
                self._dispatch(method, parts, qs)
            except (ValueError, KeyError, FileNotFoundError, PermissionError) as e:
                self._send(400, {"error": str(e)})
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                pass
            except Exception as e:  # noqa: BLE001
                log.exception("request failed")
                try:
                    self._send(500, {"error": str(e)})
                except OSError:
                    pass

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_DELETE(self):
            self._route("DELETE")

        def _serve_file(self, f, ctype, download=False):
            size = f.stat().st_size
            start, end = 0, size - 1
            rng = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
            if rng and (rng.group(1) or rng.group(2)):
                if rng.group(1):
                    start = int(rng.group(1))
                    end = int(rng.group(2)) if rng.group(2) else end
                else:
                    start = max(0, size - int(rng.group(2)))
                end = min(end, size - 1)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if download:
                self.send_header("Content-Disposition",
                                 f"attachment; filename*=UTF-8''{urllib.parse.quote(f.name)}")
            self.end_headers()
            with open(f, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def _local_video(self, raw):
            f = Path(raw or "").resolve()
            if f.suffix.lower() not in pipeline.VIDEO_EXT or not f.is_file():
                raise FileNotFoundError(f"Video not found: {raw}")
            return f

        def _need_local(self):
            if not app["local"]:
                raise PermissionError("Not available in Automation mode")

        # ------------- routes
        def _dispatch(self, m, p, qs):  # noqa: C901
            g = lambda k, d=None: qs.get(k, [d])[0]  # noqa: E731
            if m == "GET" and p in ([], ["ui"]):
                if not app["ui_file"]:
                    return self._send(200, {"app": "ShortsBot " + app["name"], "version": __version__,
                                            "docs": "automation/README.md", "health": "/health"})
                data = app["ui_file"].read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return None
            if m == "GET" and len(p) == 2 and p[0] == "static" and app["ui_file"]:
                f = app["ui_file"].parent / Path(p[1]).name
                ctype = {".png": "image/png", ".ico": "image/x-icon", ".svg": "image/svg+xml",
                         ".css": "text/css", ".js": "text/javascript"}.get(f.suffix.lower())
                if not ctype or not f.is_file():
                    return self._send(404, {"error": "not found"})
                return self._serve_file(f, ctype)
            if m == "GET" and p == ["health"]:
                return self._send(200, {"ok": True, "app": app["name"], "version": __version__})

            # --- настройки и пресеты
            if p == ["config"]:
                if m == "GET":
                    return self._send(200, cfg)
                if m == "POST":  # сохранить как настройки по умолчанию
                    body = self._body()
                    upd = {k: v for k, v in body.items() if k in SETTINGS_SECTIONS}
                    save_config(upd, app["config_path"])
                    new = deep_merge(cfg, upd)
                    cfg.clear()
                    cfg.update(new)
                    return self._send(200, cfg)
            if p and p[0] == "presets":
                pdir = resolve(cfg["paths"]["presets"])
                pdir.mkdir(parents=True, exist_ok=True)
                if m == "GET" and len(p) == 1:
                    out = []
                    for f in sorted(pdir.glob("*.json")):
                        try:
                            out.append({"name": f.stem,
                                        "settings": json.loads(f.read_text(encoding="utf-8-sig"))})
                        except ValueError:
                            pass
                    return self._send(200, out)
                if m == "POST" and len(p) == 1:
                    b = self._body()
                    name = re.sub(r'[\\/:*?"<>|]+', "_", str(b.get("name") or "")).strip()
                    if not name:
                        raise ValueError("Enter a preset name")
                    (pdir / f"{name}.json").write_text(
                        json.dumps(b.get("settings") or {}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
                    return self._send(200, {"saved": name})
                if m == "DELETE" and len(p) == 2:
                    f = pdir / f"{Path(p[1]).name}.json"
                    if f.exists():
                        f.unlink()
                    return self._send(200, {"deleted": p[1]})

            # --- библиотека / ассеты
            if m == "GET" and p == ["library"]:
                folder = resolve(cfg["paths"]["library"])
                if g("folder"):
                    self._need_local()
                    folder = Path(g("folder"))
                    if not folder.is_absolute():
                        folder = resolve(folder)
                if not folder.is_dir():
                    raise FileNotFoundError(f"Folder not found: {folder}")
                files = [file_info(cfg, f) for f in pipeline.list_videos(folder)]
                files.sort(key=lambda x: -x["mtime"])
                return self._send(200, {"folder": str(folder.resolve()), "files": files})
            if m == "DELETE" and p == ["library"]:
                f = self._local_video(g("path"))
                lib = resolve(cfg["paths"]["library"]).resolve()
                if lib not in f.parents:
                    raise PermissionError("Only files inside the library folder can be deleted")
                storage.remove_paths(cfg, [f])
                return self._send(200, {"deleted": str(f)})
            if m == "GET" and p == ["assets"]:
                return self._send(200, {
                    "loops": [file_info(cfg, f) for f in pipeline.list_videos(cfg["paths"]["loops"])],
                    "banners": [file_info(cfg, f) for f in pipeline.list_videos(cfg["paths"]["banners"])],
                    "folders": {k: str(resolve(v).resolve()) for k, v in cfg["paths"].items()},
                    "ytdlp": downloader.ytdlp_cmd() is not None,
                    "subtitles": subtitles.available(),
                    "app": app["name"],
                })
            if m == "GET" and p == ["keyprev"]:  # кадр баннера с хромакеем (PNG с прозрачностью)
                self._need_local()
                f = self._local_video(g("path"))
                ck = {"enabled": True, "color": g("color", "#00FF00"),
                      "similarity": float(g("similarity", 0.25)), "blend": float(g("blend", 0.08)),
                      "despill": g("despill", "1") == "1"}
                out = resolve(cfg["paths"]["thumbs"]) / f"keyprev_{uuid.uuid4().hex[:8]}.png"
                out.parent.mkdir(parents=True, exist_ok=True)
                r = subprocess.run([cfg["ffmpeg"]["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
                                    "-ss", f"{max(0.0, float(g('t', 1))):.2f}", "-i", str(f),
                                    "-frames:v", "1", "-vf",
                                    f"scale=640:-2,{media.chroma_filter(ck)},format=rgba", str(out)],
                                   capture_output=True, text=True, timeout=60,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if r.returncode != 0 or not out.exists():
                    return self._send(500, {"error": "keyprev failed: " + r.stderr[-300:]})
                try:
                    return self._serve_file(out, "image/png")
                finally:
                    out.unlink(missing_ok=True)
            if m == "GET" and p == ["frame"]:  # кадр для разметки вебки
                self._need_local()
                f = self._local_video(g("path"))
                t = max(0.0, float(g("t", 1)))
                out = resolve(cfg["paths"]["thumbs"]) / (
                    hashlib.sha1(f"{f}|{f.stat().st_mtime}|{t:.1f}".encode()).hexdigest()[:16] + "_f.jpg")
                if not out.exists() and not media.thumbnail(cfg, f, out, t, width=1280):
                    return self._send(404, {"error": "no frame"})
                return self._serve_file(out, "image/jpeg")
            if m == "GET" and p == ["thumb"]:
                self._need_local()
                f = self._local_video(g("path"))
                st = f.stat()
                h = hashlib.sha1(f"{f}|{st.st_mtime}|{st.st_size}".encode()).hexdigest()[:16]
                t = resolve(cfg["paths"]["thumbs"]) / f"{h}.jpg"
                if not t.exists():
                    info = probe_cached(cfg, f)
                    at = min(3.0, (info or {}).get("duration", 2) / 3)
                    if not media.thumbnail(cfg, f, t, at):
                        return self._send(404, {"error": "no thumbnail"})
                return self._serve_file(t, "image/jpeg")
            if m == "GET" and p == ["media"]:
                self._need_local()
                f = self._local_video(g("path"))
                return self._serve_file(f, "video/mp4")
            if m == "POST" and p == ["open"]:
                self._need_local()
                target = Path(self._body().get("path") or "")
                if not target.exists():
                    raise FileNotFoundError(str(target))
                if target.is_file():
                    subprocess.Popen(["explorer", "/select,", str(target)])  # noqa: S603,S607
                else:
                    os.startfile(str(target))  # noqa: S606
                return self._send(200, {"opened": str(target)})
            if m == "POST" and p == ["import"]:  # скопировать выбранные файлы в библиотеку
                self._need_local()
                lib = resolve(cfg["paths"]["library"])
                lib.mkdir(parents=True, exist_ok=True)
                done = []
                for raw in self._body().get("paths") or []:
                    src = Path(raw)
                    if not src.is_file() or src.suffix.lower() not in pipeline.VIDEO_EXT:
                        continue
                    if lib.resolve() in src.resolve().parents:
                        done.append(str(src))
                        continue
                    dst = lib / src.name
                    if dst.exists():
                        dst = lib / f"{src.stem}_{uuid.uuid4().hex[:4]}{src.suffix}"
                    tmp = dst.with_name(dst.name + ".copying")
                    import shutil
                    shutil.copy2(src, tmp)
                    tmp.replace(dst)
                    done.append(str(dst))
                return self._send(200, {"imported": done})

            # --- скачивание по ссылке
            if p == ["downloads"]:
                if m == "GET":
                    return self._send(200, downloader.list_tasks())
                if m == "POST":
                    b = self._body()
                    dest = cfg["paths"]["library"]
                    if b.get("dest") and app["local"]:
                        dest = b["dest"]
                    return self._send(201, downloader.start(cfg, b.get("url", ""), resolve(dest)))

            # --- задачи
            if m == "POST" and p == ["jobs"]:
                req = pipeline.normalize_request(cfg, self._body())
                src = pipeline.resolve_input(cfg, req["input"])
                jid = db.create_job(req["mode"], src, req["overrides"], req["meta"],
                                    req["webhook_url"], req["priority"])
                return self._send(201, db.get_job(jid))
            if m == "GET" and p == ["jobs"]:
                return self._send(200, db.list_jobs(g("status"), int(g("limit", 50))))
            if m == "POST" and p == ["jobs", "clear"]:  # убрать завершённые задачи из истории
                b = self._body()
                ids = b.get("ids")
                return self._send(200, {"removed": db.delete_jobs(ids=ids)})
            if m == "GET" and len(p) == 2 and p[0] == "jobs":
                job = db.get_job(p[1], with_clips=True)
                if not job:
                    return self._send(404, {"error": "job not found"})
                job["clips"] = [pipeline.clip_public(cfg, c) for c in job["clips"]]
                return self._send(200, job)
            if m == "POST" and len(p) == 3 and p[0] == "jobs" and p[2] in ("retry", "cancel"):
                (db.retry_job if p[2] == "retry" else db.cancel_job)(p[1])
                return self._send(200, db.get_job(p[1]))
            if m == "POST" and p == ["scan"]:
                return self._send(200, {"queued": pipeline.scan_input(cfg, db)})

            # --- загрузка файла сырыми байтами: POST /upload?filename=x.mp4&dest=library|loops|banners|cut|short
            if m == "POST" and p == ["upload"]:
                dest = g("dest") or g("mode") or ""
                dirs = {"library": cfg["paths"]["library"], "loops": cfg["paths"]["loops"],
                        "banners": cfg["paths"]["banners"],
                        "cut": Path(cfg["paths"]["input"]) / "cut",
                        "short": Path(cfg["paths"]["input"]) / "short"}
                sub = resolve(dirs.get(dest, cfg["paths"]["input"]))
                sub.mkdir(parents=True, exist_ok=True)
                name = Path(g("filename", "upload.mp4")).name
                ext = Path(name).suffix.lower() or ".mp4"
                if ext not in pipeline.VIDEO_EXT:
                    raise ValueError(f"Unsupported format: {ext}")
                stem = re.sub(r'[\\/:*?"<>|]+', "_", Path(name).stem).strip() or "upload"
                dst = sub / f"{stem}{ext}"
                if dst.exists():
                    dst = sub / f"{stem}_{uuid.uuid4().hex[:4]}{ext}"
                n = int(self.headers.get("Content-Length") or 0)
                tmp = dst.with_name(dst.name + ".uploading")
                with open(tmp, "wb") as f:
                    left = n
                    while left > 0:
                        chunk = self.rfile.read(min(left, 1 << 20))
                        if not chunk:
                            break
                        f.write(chunk)
                        left -= len(chunk)
                tmp.replace(dst)
                resp = {"input": str(dst), "bytes": n, "file": file_info(cfg, dst)}
                if g("enqueue", "1") != "0" and dest in ("cut", "short"):
                    meta = {}
                    if g("meta"):
                        try:
                            meta = json.loads(g("meta"))
                        except ValueError:
                            pass
                    jid = db.create_job(dest, dst, meta=meta, webhook_url=g("webhook_url", ""))
                    resp["job"] = db.get_job(jid)
                return self._send(201, resp)

            # --- хранилище, очистка, архивы
            if m == "GET" and p in (["storage"], ["stats"]):
                return self._send(200, storage.stats(cfg, db))
            if m == "POST" and p == ["cleanup"]:
                b = self._body()
                if not app["local"]:
                    b["recycle"] = False if b.get("recycle") is None else b["recycle"]
                return self._send(200, storage.cleanup(cfg, db, b))
            if m == "POST" and p == ["archive"]:
                b = self._body()
                ids = b.get("ids") or []
                if b.get("job_id"):
                    ids += [c["id"] for c in db.list_clips(job_id=b["job_id"], limit=10000)
                            if c["status"] != "deleted"]
                if b.get("status"):
                    ids += [c["id"] for c in db.list_clips(status=b["status"], limit=10000)]
                dest = None
                if b.get("dest"):
                    self._need_local()
                    dest = Path(b["dest"])
                r = storage.build_zip(cfg, db, list(dict.fromkeys(ids)), dest=dest,
                                      include_srt=b.get("include_srt", True),
                                      include_json=b.get("include_json", False))
                if dest is None:
                    archives[r["name"]] = r["path"]
                    r["download_url"] = (f"{pipeline.base_url(cfg)}/archive/"
                                         f"{urllib.parse.quote(r['name'])}")
                if b.get("delete_after"):
                    r["cleanup"] = storage.delete_clips(cfg, db, db.clips_by_ids(ids))
                return self._send(201, r)
            if m == "GET" and len(p) == 2 and p[0] == "archive":
                root = resolve(cfg["paths"]["archives"]).resolve()
                f = (root / Path(p[1]).name).resolve()
                if root not in f.parents or not f.is_file():
                    return self._send(404, {"error": "archive not found (expired?)"})
                return self._serve_file(f, "application/zip", download=True)
            if m == "DELETE" and len(p) == 2 and p[0] == "archive":
                root = resolve(cfg["paths"]["archives"]).resolve()
                f = (root / Path(p[1]).name).resolve()
                if root in f.parents and f.is_file():
                    f.unlink()
                return self._send(200, {"deleted": p[1]})

            # --- клипы и очередь публикации
            q = cfg["queue"]
            if m == "GET" and p == ["clips"]:
                clips = db.list_clips(job_id=g("job_id"), status=g("status"),
                                      platform=g("platform"), limit=int(g("limit", 100)),
                                      newest_first=g("order") == "desc")
                return self._send(200, [pipeline.clip_public(cfg, c) for c in clips])
            if m == "POST" and p == ["clips", "delete"]:
                clips = [c for c in db.clips_by_ids(self._body().get("ids") or [])
                         if c["status"] != "deleted"]
                return self._send(200, storage.delete_clips(cfg, db, clips))
            if m == "POST" and p == ["clips", "next"]:
                platform = (self._body().get("platform") or g("platform") or "").strip()
                if not platform:
                    raise ValueError("platform is required (tiktok/youtube/...)")
                clip = db.claim_clip(platform, float(q["claim_timeout_minutes"]),
                                     int(q["max_publish_attempts"]))
                if not clip:
                    return self._send(200, {"empty": True})
                return self._send(200, dict(pipeline.clip_public(cfg, clip), empty=False,
                                            platform=platform))
            if len(p) >= 2 and p[0] == "clips":
                clip = db.get_clip(p[1])
                if not clip:
                    return self._send(404, {"error": "clip not found"})
                if m == "GET" and len(p) == 2:
                    return self._send(200, pipeline.clip_public(cfg, clip))
                if m == "POST" and len(p) == 3 and p[2] in ("published", "failed", "release"):
                    b = self._body()
                    platform = b.get("platform") or g("platform")
                    if not platform:
                        raise ValueError("platform is required")
                    status = "published" if p[2] == "published" else "failed"
                    db.mark_post(clip["id"], platform, status, b.get("url"), b.get("error"))
                    _after_publish(cfg, db, clip)
                    return self._send(200, pipeline.clip_public(cfg, db.get_clip(clip["id"])))
                if m == "DELETE" and len(p) == 2:
                    storage.delete_clips(cfg, db, [clip])
                    return self._send(200, {"deleted": clip["id"]})

            # --- отдача файла: GET /files/<rel_path>
            if m == "GET" and p and p[0] == "files":
                out_root = resolve(cfg["paths"]["output"]).resolve()
                f = (out_root / "/".join(p[1:])).resolve()
                if out_root not in f.parents or not f.is_file():
                    return self._send(404, {"error": "file not found"})
                ctype = {".mp4": "video/mp4", ".srt": "text/plain; charset=utf-8"}.get(
                    f.suffix.lower(), "application/json")
                return self._serve_file(f, ctype, download=g("download") == "1")
            return self._send(404, {"error": f"no route {m} /{'/'.join(p)}"})

    return H


def _after_publish(cfg, db, clip):
    q = cfg["queue"]
    need = set(q.get("platforms") or [])
    if need and need <= db.published_platforms(clip["id"]):
        db.set_clip_status(clip["id"], "published")
        if q.get("delete_file_when_published"):
            storage.delete_clips(cfg, db, [clip])
            db.set_clip_status(clip["id"], "published")


def start(cfg, app, port=None):
    """Запустить сервер + воркеры в фоне. Возвращает (httpd, stop_event, url)."""
    db = DB(cfg)
    db.requeue_stuck()
    for k in ("library", "presets", "loops", "banners", "output"):
        resolve(cfg["paths"][k]).mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    threads = [threading.Thread(target=worker_loop, args=(cfg, db, stop), daemon=True)
               for _ in range(max(1, int(cfg["server"].get("workers", 1))))]
    if app["auto_scan"]:
        threads.append(threading.Thread(target=scanner_loop, args=(cfg, db, stop), daemon=True))
    if app["retention"]:
        threads.append(threading.Thread(target=retention_loop, args=(cfg, db, stop), daemon=True))
    host = cfg["server"]["host"]
    port = int(cfg["server"]["port"] if port is None else port)
    ThreadingHTTPServer.daemon_threads = True
    httpd = ThreadingHTTPServer((host, port), make_handler(cfg, db, app))
    cfg["server"]["port"] = httpd.server_address[1]  # если port=0 — реальный свободный порт
    for t in threads:
        t.start()
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{cfg['server']['port']}"
    return httpd, stop, url


def serve(cfg, app, on_ready=None):
    """Блокирующий запуск (Automation)."""
    httpd, stop, url = start(cfg, app)
    log.info("ShortsBot %s on %s  (output: %s)", app["name"], url, resolve(cfg["paths"]["output"]))
    if on_ready:
        threading.Timer(0.5, on_ready).start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        httpd.shutdown()
        httpd.server_close()

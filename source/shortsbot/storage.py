"""Хранилище: размеры папок, очистка (в Корзину на Windows), ZIP-архивы готовых клипов."""
import logging
import os
import shutil
import time
import uuid
import zipfile
from pathlib import Path

from .config import resolve

log = logging.getLogger("shortsbot")
DAY = 86400

# что показываем на странице «Хранилище» (ключ -> подпись, путь из cfg["paths"])
AREAS = (
    ("output", "Finished clips"),
    ("library", "Source library"),
    ("processed", "Processed sources"),
    ("failed", "Failed sources"),
    ("thumbs", "Previews (cache)"),
    ("transcripts", "Transcripts (cache)"),
    ("tmp", "Temporary files"),
    ("archives", "ZIP archives"),
    ("logs", "Logs"),
)
CACHE_AREAS = ("thumbs", "transcripts", "tmp")


def _inside(p, root):
    try:
        Path(p).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def dir_size(path):
    total = files = 0
    path = Path(path)
    if not path.exists():
        return 0, 0
    for root, _dirs, names in os.walk(path):
        for n in names:
            try:
                total += os.path.getsize(os.path.join(root, n))
                files += 1
            except OSError:
                pass
    return total, files


def _area_path(cfg, key):
    return resolve(cfg["paths"].get(key) or key)


def stats(cfg, db):
    areas = []
    for key, label in AREAS:
        p = _area_path(cfg, key).resolve()
        size, files = dir_size(p)
        areas.append({"key": key, "label": label, "path": str(p), "bytes": size, "files": files,
                      "cache": key in CACHE_AREAS})
    out_root = _area_path(cfg, "output")
    try:
        du = shutil.disk_usage(out_root if out_root.exists() else resolve("."))
        disk = {"total": du.total, "free": du.free, "used": du.used}
    except OSError:
        disk = None
    return {"areas": areas, "clips": db.clip_counts(), "jobs": db.job_counts(), "disk": disk,
            "total_bytes": sum(a["bytes"] for a in areas)}


# ---------------------------------------------------------------- удаление
def _recycle(paths):
    """Отправить файлы в Корзину Windows. Возвращает True при успехе."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                    ("pFrom", ctypes.c_void_p), ("pTo", ctypes.c_void_p),
                    ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    ok = True
    for i in range(0, len(paths), 200):
        chunk = paths[i:i + 200]
        buf = ctypes.create_unicode_buffer("\0".join(str(Path(p).resolve()) for p in chunk) + "\0\0")
        op = SHFILEOPSTRUCTW()
        op.wFunc = 3                                    # FO_DELETE
        op.pFrom = ctypes.addressof(buf)
        op.fFlags = 0x40 | 0x10 | 0x4 | 0x400           # ALLOWUNDO|NOCONFIRMATION|SILENT|NOERRORUI
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc != 0 or op.fAnyOperationsAborted:
            ok = False
    return ok


def remove_paths(cfg, paths, recycle=None):
    """Удалить файлы/папки. recycle=None -> из настроек storage.use_recycle_bin."""
    paths = [Path(p) for p in paths if Path(p).exists()]
    if not paths:
        return 0, 0
    freed = 0
    for p in paths:
        freed += dir_size(p)[0] if p.is_dir() else p.stat().st_size
    if recycle is None:
        recycle = bool((cfg.get("storage") or {}).get("use_recycle_bin", True))
    if recycle and os.name == "nt":
        try:
            _recycle(paths)
        except Exception:  # noqa: BLE001
            log.exception("recycle bin failed, deleting permanently")
    for p in paths:  # всё, что не ушло в Корзину, удаляем насовсем
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            elif p.exists():
                p.unlink()
        except OSError as e:
            log.warning("cannot delete %s: %s", p, e)
    return len(paths), freed


def clip_files(clip):
    p = Path(clip["path"])
    return [f for f in (p, p.with_suffix(".json"), p.with_suffix(".srt")) if f.exists()]


def _prune_empty_dirs(dirs, root):
    """Удалить опустевшие папки (например output/2026-12-03), только внутри root."""
    root = Path(root).resolve()
    for d in sorted({Path(x).resolve() for x in dirs}, key=lambda x: -len(x.parts)):
        if d != root and _inside(d, root):
            try:
                d.rmdir()  # только пустые
            except OSError:
                pass


def delete_clips(cfg, db, clips, recycle=None):
    if not clips:
        return {"clips_deleted": 0, "files": 0, "freed_bytes": 0}
    out_root = _area_path(cfg, "output")
    files = []
    for c in clips:
        files += [f for f in clip_files(c) if _inside(f, out_root)]
    n, freed = remove_paths(cfg, files, recycle)
    for c in clips:
        db.set_clip_status(c["id"], "deleted")
    _prune_empty_dirs([f.parent for f in files], out_root)
    return {"clips_deleted": len(clips), "files": n, "freed_bytes": freed}


def _old_files(folder, older_than_days):
    folder = Path(folder)
    if not folder.exists():
        return []
    limit = time.time() - older_than_days * DAY
    out = []
    for f in folder.rglob("*"):
        try:
            if f.is_file() and (older_than_days <= 0 or f.stat().st_mtime < limit):
                out.append(f)
        except OSError:
            pass
    return out


def cleanup(cfg, db, req):
    """Очистка по запросу.

    req = {
      "clips": "all" | "published" | "ready" | [id, ...] | None,
      "older_than_days": 0,          # для clips/processed/failed/logs (0 = все)
      "cache": bool, "processed": bool, "failed": bool, "archives": bool, "logs": bool,
      "history": bool,               # убрать из списка завершённые задачи без клипов
      "recycle": bool | None,
    }
    """
    days = float(req.get("older_than_days") or 0)
    recycle = req.get("recycle")
    res = {"clips_deleted": 0, "files": 0, "freed_bytes": 0, "jobs_removed": 0}

    def add(r):
        res["files"] += r[0]
        res["freed_bytes"] += r[1]

    sel = req.get("clips")
    if sel:
        if isinstance(sel, list):
            clips = db.clips_by_ids(sel)
            clips = [c for c in clips if c["status"] != "deleted"]
        else:
            statuses = {"all": ("ready", "published"), "published": ("published",),
                        "ready": ("ready",)}.get(sel, ())
            ts = time.time() - days * DAY if days > 0 else time.time() + 1
            clips = db.clips_older_than(ts, statuses) if statuses else []
        r = delete_clips(cfg, db, clips, recycle)
        res["clips_deleted"] = r["clips_deleted"]
        res["files"] += r["files"]
        res["freed_bytes"] += r["freed_bytes"]

    if req.get("cache"):
        for key in CACHE_AREAS:
            add(remove_paths(cfg, _old_files(_area_path(cfg, key), 0), recycle=False))
    for key in ("processed", "failed", "library"):
        if req.get(key):
            add(remove_paths(cfg, _old_files(_area_path(cfg, key), days), recycle))
    if req.get("archives"):
        add(remove_paths(cfg, _old_files(_area_path(cfg, "archives"), 0), recycle=False))
    if req.get("logs"):
        add(remove_paths(cfg, _old_files(_area_path(cfg, "logs"), days), recycle=False))
    if req.get("history"):
        res["jobs_removed"] = len(db.delete_jobs(
            older_than=(time.time() - days * DAY) if days > 0 else None))
    return res


def retention_run(cfg, db):
    """Автоочистка по cfg["retention"] (вызывается периодически в Automation)."""
    r = cfg.get("retention") or {}
    now = time.time()
    total = {"clips_deleted": 0, "files": 0, "freed_bytes": 0, "jobs_removed": 0}

    def acc(x):
        for k in total:
            total[k] += x.get(k, 0) if isinstance(x, dict) else 0

    if float(r.get("clips_days") or 0) > 0:
        acc(delete_clips(cfg, db, db.clips_older_than(now - float(r["clips_days"]) * DAY,
                                                      ("ready", "published"))))
    if float(r.get("published_days") or 0) > 0:
        acc(delete_clips(cfg, db, db.clips_older_than(now - float(r["published_days"]) * DAY,
                                                      ("published",))))
    for key, days_key in (("processed", "processed_days"), ("failed", "processed_days"),
                          ("logs", "logs_days")):
        d = float(r.get(days_key) or 0)
        if d > 0:
            n, freed = remove_paths(cfg, _old_files(_area_path(cfg, key), d), recycle=None)
            total["files"] += n
            total["freed_bytes"] += freed
    d = float(r.get("cache_days") or 0)
    if d > 0:
        for key in CACHE_AREAS:
            n, freed = remove_paths(cfg, _old_files(_area_path(cfg, key), d), recycle=False)
            total["files"] += n
            total["freed_bytes"] += freed
    h = float(r.get("archives_hours") or 0)
    if h > 0:
        n, freed = remove_paths(cfg, _old_files(_area_path(cfg, "archives"), h / 24), recycle=False)
        total["files"] += n
        total["freed_bytes"] += freed
    if float(r.get("jobs_days") or 0) > 0:
        total["jobs_removed"] = len(db.delete_jobs(older_than=now - float(r["jobs_days"]) * DAY))
    return total


# ---------------------------------------------------------------- ZIP
def build_zip(cfg, db, clip_ids, dest=None, include_srt=True, include_json=False, progress=None):
    """Собрать ZIP из клипов. dest=None -> data/archives/<token>.zip. Возвращает dict."""
    clips = [c for c in db.clips_by_ids(clip_ids) if Path(c["path"]).exists()]
    if not clips:
        raise ValueError("No files to archive (clips deleted or not selected)")
    if dest is None:
        token = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        dest = _area_path(cfg, "archives") / f"clips_{token}.zip"
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    names, total = set(), 0
    files = []
    for c in clips:
        for f in clip_files(c):
            if f.suffix == ".srt" and not include_srt:
                continue
            if f.suffix == ".json" and not include_json:
                continue
            files.append(f)
    size_all = sum(f.stat().st_size for f in files) or 1
    done = 0
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
        for f in files:
            arc = f.name
            k = 2
            while arc.lower() in names:
                arc = f"{f.stem}_{k}{f.suffix}"
                k += 1
            names.add(arc.lower())
            z.write(f, arc)
            done += f.stat().st_size
            total += 1
            if progress:
                progress(done / size_all)
    tmp.replace(dest)
    return {"path": str(dest), "name": dest.name, "files": total, "clips": len(clips),
            "bytes": dest.stat().st_size}

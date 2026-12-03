"""Логика обработки: план нарезки, выбор залипалки/баннера, уникализация, запуск FFmpeg."""
import json
import logging
import os
import random
import re
import shutil
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from . import media
from .config import ROOT, deep_merge, resolve

log = logging.getLogger("shortsbot")
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


# ---------------------------------------------------------------- запрос -> задача
def normalize_request(cfg, body):
    """
    Принимает тело запроса из n8n/CLI. Помимо полного "overrides" понимает короткие поля:
      mode, layout (stacked|vertical|facecam), banner (true/false/путь к файлу), banner_at,
      segment_seconds, loop_file, max_duration, cam/game ({x,y,w,h} в долях кадра),
      subtitles (true/false), subtitles_language
    """
    body = dict(body or {})
    ov = load_preset(cfg, body["preset"]) if body.get("preset") else {}
    ov = deep_merge(ov, body.get("overrides") or {})
    if "layout" in body:
        ov.setdefault("layout", {})["type"] = body["layout"]
    for k in ("cam", "game"):
        if isinstance(body.get(k), dict):
            ov.setdefault("layout", {}).setdefault("facecam", {})[k] = body[k]
    if "subtitles" in body:
        s = body["subtitles"]
        so = ov.setdefault("subtitles", {})
        if isinstance(s, dict):
            so.update(s)
        else:
            so["enabled"] = bool(s)
    if body.get("subtitles_language"):
        ov.setdefault("subtitles", {})["language"] = body["subtitles_language"]
    if "banner" in body:
        b = body["banner"]
        bo = ov.setdefault("banner", {})
        if isinstance(b, bool):
            bo["enabled"] = b
        elif isinstance(b, str) and b:
            bo.update(enabled=True, selection="fixed", file=b)
        elif isinstance(b, dict):
            bo.update(b)
    if "banner_at" in body:
        ov.setdefault("banner", {})["at"] = body["banner_at"]
    if "segment_seconds" in body:
        ov.setdefault("cut", {})["segment_seconds"] = body["segment_seconds"]
    if "max_duration" in body:
        ov.setdefault("short", {})["max_duration"] = body["max_duration"]
    if "loop_file" in body:
        ov.setdefault("loop_video", {}).update(selection="fixed", file=body["loop_file"])
    mode = body.get("mode") or ov.pop("mode", None) or cfg["mode"]
    if mode not in ("cut", "short"):
        raise ValueError("mode must be 'cut' or 'short'")
    src = body.get("input") or body.get("path") or body.get("url")
    if not src:
        raise ValueError("the input field is required (file path or http(s) URL)")
    return {"mode": mode, "input": src, "overrides": ov, "meta": body.get("meta") or {},
            "webhook_url": body.get("webhook_url", ""), "priority": int(body.get("priority", 0))}


def resolve_input(cfg, src):
    if re.match(r"^https?://", str(src), re.I):
        return download(cfg, src)
    p = Path(str(src))
    for cand in ([p] if p.is_absolute() else [resolve(cfg["paths"]["input"]) / p, ROOT / p, p]):
        if cand.exists():
            return cand.resolve()
    raise FileNotFoundError(f"Input file not found: {src}")


def download(cfg, url):
    """Прямая ссылка на файл или YouTube/TikTok/Instagram (через yt-dlp)."""
    from . import downloader
    d = resolve(cfg["paths"]["input"]) / "_downloads"
    return downloader.fetch(cfg, url, d).resolve()


def load_preset(cfg, name):
    f = resolve(cfg["paths"]["presets"]) / f"{Path(str(name)).name}.json"
    if not f.exists():
        raise FileNotFoundError(f"Preset not found: {name}")
    data = json.loads(f.read_text(encoding="utf-8-sig"))
    return data.get("settings", data) if isinstance(data, dict) else {}


def safe_name(s, maxlen=40):
    s = re.sub(r"[^\w\-]+", "_", str(s), flags=re.ASCII).strip("_")
    return s[:maxlen]


# ---------------------------------------------------------------- план нарезки
def plan_segments(cfg, duration, mode):
    if mode == "short":
        md = float(cfg["short"].get("max_duration") or 0)
        return [(0.0, min(duration, md) if md > 0 else duration)]
    c = cfg["cut"]
    seg = float(c["segment_seconds"])
    if seg <= 0:
        raise ValueError("cut.segment_seconds must be > 0")
    start = max(0.0, float(c.get("start_offset", 0)))
    end = duration - max(0.0, float(c.get("end_trim", 0)))
    if end - start <= 0.5:
        raise ValueError("Nothing left of the video after start_offset/end_trim")
    segs, t = [], start
    while end - t > 0.05:
        segs.append([t, min(seg, end - t)])
        t += seg
    min_last = float(c.get("min_last_segment", 0))
    if len(segs) > 1 and segs[-1][1] < min_last:
        last = segs.pop()
        if c.get("merge_short_last", True):
            segs[-1][1] += last[1]
    mx = int(c.get("max_segments") or 0)
    if mx > 0:
        segs = segs[:mx]
    return [(round(s, 3), round(d, 3)) for s, d in segs]


# ---------------------------------------------------------------- залипалка / баннер
def list_videos(folder):
    folder = resolve(folder)
    if folder.is_file():
        return [folder]
    if not folder.exists():
        return []
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in VIDEO_EXT and p.is_file())


def _asset(name, folder):
    """Файл ассета: абсолютный путь, имя в папке ассетов или путь от корня проекта."""
    f = Path(str(name))
    for cand in ([f] if f.is_absolute() else [resolve(folder) / f, resolve(f)]):
        if cand.is_file():
            return cand
    return None


def _pool(sel_files, folder, what):
    """Список доступных файлов: отмеченные (если есть и существуют) либо все из папки."""
    chosen = [a for a in (_asset(x, folder) for x in (sel_files or [])) if a]
    files = chosen or list_videos(folder)
    if not files:
        raise FileNotFoundError(f"No {what} files in folder {resolve(folder)}")
    return files


def pick_loop(cfg, db, rng):
    lc = cfg["loop_video"]
    folder = cfg["paths"]["loops"]
    if lc.get("selection") == "fixed" and lc.get("file"):
        f = _asset(lc["file"], folder)
        if not f:
            raise FileNotFoundError(f"Loop video not found: {lc['file']}")
        return f
    files = _pool(lc.get("files"), folder, "loop video")
    if lc.get("selection") == "sequential":
        return files[db.next_counter("loop_seq") % len(files)]
    return rng.choice(files)


def pick_banner(cfg, rng):
    bc = cfg["banner"]
    folder = bc.get("path") or cfg["paths"]["banners"]
    if bc.get("selection") == "fixed" and bc.get("file"):
        f = _asset(bc["file"], cfg["paths"]["banners"]) or _asset(bc["file"], folder)
        if not f:
            raise FileNotFoundError(f"Banner not found: {bc['file']}")
        return f
    return rng.choice(_pool(bc.get("files"), folder, "banner"))


def banner_time(at, D, fps):
    if isinstance(at, str):
        a = at.strip().lower()
        if a in ("middle", "center", "mid"):
            t = D / 2
        elif a.endswith("%"):
            t = D * float(a[:-1]) / 100.0
        else:
            t = float(a)
    else:
        t = float(at)
    if t < 0:  # отрицательное = от конца
        t = D + t
    t = min(max(t, 1.0 / fps), D - 1.0 / fps)
    return media.frame_round(t, fps)


# ---------------------------------------------------------------- уникализация
def gen_params(cfg, rng):
    u = cfg["uniqueness"]
    U = lambda key, dflt: rng.uniform(*u.get(key, dflt))  # noqa: E731
    if not u.get("enabled", True):
        return {"zoom": 1.0, "ox": 0.5, "oy": 0.5, "loop_ox": 0.5, "loop_oy": 0.5,
                "speed": 1.0, "pitch": 1.0, "volume_db": 0.0, "noise": 0, "color": None,
                "mirror": False, "crf": 21, "strip_metadata": bool(u.get("strip_metadata", True))}
    return {
        "zoom": round(U("zoom", [1, 1]), 4),
        "ox": round(rng.uniform(0.2, 0.8), 3), "oy": round(rng.uniform(0.2, 0.8), 3),
        "loop_ox": round(rng.uniform(0, 1), 3), "loop_oy": round(rng.uniform(0, 1), 3),
        "speed": round(U("speed", [1, 1]), 4),
        "pitch": round(U("pitch", [1, 1]), 4),
        "volume_db": round(U("volume_db", [0, 0]), 2),
        "noise": int(round(U("noise", [0, 0]))),
        "color": {
            "brightness": round(U("brightness", [0, 0]), 4),
            "contrast": round(U("contrast", [1, 1]), 4),
            "saturation": round(U("saturation", [1, 1]), 4),
            "gamma": round(U("gamma", [1, 1]), 4),
            "hue": round(U("hue_degrees", [0, 0]), 2),
        },
        "mirror": rng.random() < float(u.get("mirror_chance", 0)),
        "crf": int(round(U("crf", [21, 21]))),
        "strip_metadata": bool(u.get("strip_metadata", True)),
    }


# ---------------------------------------------------------------- основная обработка
def process_job(base_cfg, db, job, progress=None):
    progress = progress or (lambda frac, text: None)
    cfg = deep_merge(base_cfg, job.get("overrides") or {})
    meta = job.get("meta") or {}
    seed = meta.get("seed") if isinstance(meta, dict) else None
    rng = random.Random(seed if seed is not None else int.from_bytes(os.urandom(8), "big"))
    mode = job["mode"]
    fps = int(cfg["video"]["fps"])

    src = resolve_input(cfg, job["input"])
    info = media.probe(cfg, src)
    segments = plan_segments(cfg, info["duration"], mode)
    layout = cfg["layout"]["type"]
    if layout not in ("stacked", "vertical", "facecam"):
        raise ValueError("layout.type must be 'stacked', 'vertical' or 'facecam'")

    bcfg = cfg["banner"]
    banner_cache = {}

    def banner_for_clip():
        bpath = pick_banner(cfg, rng)
        if bpath not in banner_cache:
            bp = media.probe(cfg, bpath)
            bdur = bp["duration"]
            if float(bcfg.get("max_seconds") or 0) > 0:
                bdur = min(bdur, float(bcfg["max_seconds"]))
            banner_cache[bpath] = {"path": bpath, "dur": media.frame_round(bdur, fps),
                                   "has_audio": bp["has_audio"]}
        return banner_cache[bpath]

    # --- субтитры: распознаём один раз весь нужный диапазон исходника
    sc = cfg["subtitles"]
    words = None
    sub_share = 0.0
    if sc.get("enabled"):
        if not info["has_audio"]:
            log.warning("job %s: no audio in the video, subtitles skipped", job["id"])
        else:
            from . import subtitles
            sub_share = 0.35
            progress(0, "recognizing speech")
            rng_start = segments[0][0]
            rng_end = segments[-1][0] + segments[-1][1]
            words = subtitles.transcribe(cfg, src, rng_start, rng_end,
                                         progress=lambda f: progress(f * sub_share, "recognizing speech"))

    out_dir = resolve(cfg["paths"]["output"]) / time.strftime("%Y-%m-%d")
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = resolve(cfg["paths"].get("tmp") or "data/tmp")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_name(src.stem) or "clip"
    clips = []
    n = len(segments)
    for i, (start, sdur) in enumerate(segments, 1):
        p = gen_params(cfg, rng)
        D = media.frame_round(sdur / p["speed"], fps)
        clip = {"main": src, "start": start, "src_dur": sdur, "has_audio": info["has_audio"],
                "src_w": info["width"], "src_h": info["height"],
                "layout": layout, "layout_cfg": cfg["layout"].get(layout, {}), "p": p,
                "banner": None, "banner_cfg": bcfg}
        if layout == "stacked":
            lp = pick_loop(cfg, db, rng)
            ldur = media.probe(cfg, lp)["duration"]
            clip["loop"] = lp
            clip["loop_offset"] = (round(rng.uniform(0, max(0.0, ldur - 0.5)), 3)
                                   if cfg["loop_video"].get("random_start", True) else 0.0)
        if bcfg.get("enabled") and D >= float(bcfg.get("min_clip_seconds", 0)):
            clip["banner"] = dict(banner_for_clip(), at=banner_time(bcfg.get("at", "50%"), D, fps))

        cid = f"{job['id']}-p{i:02d}"
        name = f"{stem}_{job['id'][-6:]}_p{i:02d}.mp4"
        out_dir.mkdir(parents=True, exist_ok=True)  # папку могла убрать очистка
        final = out_dir / name
        tmp = out_dir / (name + ".part")

        cw = []
        if words is not None:
            from . import subtitles
            cw = subtitles.clip_words(words, start, sdur, p["speed"], D)
            if cw:
                ass = tmp_dir / f"{cid}.ass"
                subtitles.build_ass(sc, cw, int(cfg["video"]["width"]), int(cfg["video"]["height"]), ass)
                clip["subs"] = ass
                fd = sc.get("fonts_dir")
                clip["fonts_dir"] = fd if fd and Path(fd).is_dir() else None

        cmd, res = media.build_command(cfg, clip, tmp)
        log.info("job %s: clip %d/%d (%.1fs from %.1fs)", job["id"], i, n, sdur, start)
        text = f"clip {i}/{n}"
        span = 1.0 - sub_share
        progress(sub_share + span * (i - 1) / n, text)
        media.run(cfg, cmd, resolve(cfg["paths"]["logs"]) / f"{cid}.log",
                  on_progress=lambda f, i=i, text=text: progress(sub_share + span * (i - 1 + f) / n, text),
                  total=res["duration"])
        os.replace(tmp, final)
        if clip.get("subs"):
            Path(clip["subs"]).unlink(missing_ok=True)
            if sc.get("save_srt", True):
                from . import subtitles
                b = clip["banner"]
                subtitles.build_srt(sc, subtitles.shift_for_banner(
                    cw, res["banner_at"], b["dur"] if b else 0), final.with_suffix(".srt"))

        params = {"uniq": p, "layout": layout,
                  "loop": str(clip.get("loop")) if clip.get("loop") else None,
                  "loop_offset": clip.get("loop_offset"),
                  "banner": str(clip["banner"]["path"]) if clip["banner"] else None,
                  "banner_at": res["banner_at"],
                  "banner_duration": clip["banner"]["dur"] if clip["banner"] else None,
                  "content_duration": res["content_duration"],
                  "subtitles": bool(clip.get("subs")),
                  "text": " ".join(w["w"] for w in cw) if cw else None,
                  "srt": str(final.with_suffix(".srt")) if clip.get("subs") and sc.get("save_srt", True)
                  else None}
        rec = {"id": cid, "job_id": job["id"], "idx": i, "path": str(final),
               "rel_path": final.relative_to(resolve(cfg["paths"]["output"])).as_posix(),
               "duration": res["duration"], "source_start": start, "source_duration": sdur,
               "params": params, "meta": meta}
        db.add_clip(rec)
        sidecar = dict(rec, source=str(src), mode=mode, clip_count=len(segments))
        final.with_suffix(".json").write_text(json.dumps(sidecar, ensure_ascii=False, indent=2),
                                              encoding="utf-8")
        clips.append(rec)

    # исходник из папки input -> в _done
    if _inside(src, resolve(cfg["paths"]["input"])):
        if cfg["queue"].get("move_processed", True) and "_downloads" not in src.parts:
            move_with_sidecar(src, resolve(cfg["paths"]["processed"]))
    return clips


def _inside(path, folder):
    try:
        Path(path).resolve().relative_to(Path(folder).resolve())
        return True
    except ValueError:
        return False


def move_with_sidecar(src, dst_dir):
    dst_dir.mkdir(parents=True, exist_ok=True)
    for f in (src, src.with_name(src.name + ".json")):
        if f.exists():
            target = dst_dir / f.name
            if target.exists():
                target = dst_dir / f"{f.stem}_{uuid.uuid4().hex[:4]}{f.suffix}"
            shutil.move(str(f), str(target))


# ---------------------------------------------------------------- сканирование папки input
def scan_input(cfg, db):
    """input/cut/* -> режим cut, input/short/* -> режим short, input/* -> cfg.mode.
    Рядом можно положить <video>.json с overrides/meta для конкретного ролика."""
    root = resolve(cfg["paths"]["input"])
    created = []
    for sub, mode in ((root / "cut", "cut"), (root / "short", "short"), (root, cfg["mode"])):
        if not sub.exists():
            continue
        for f in sorted(sub.iterdir()):
            if not f.is_file() or f.suffix.lower() not in VIDEO_EXT:
                continue
            if time.time() - f.stat().st_mtime < 5:   # файл ещё копируется
                continue
            if db.input_known(f.resolve()):
                continue
            body = {"input": str(f.resolve()), "mode": mode}
            side = f.with_name(f.name + ".json")
            if side.exists():
                try:
                    extra = json.loads(side.read_text(encoding="utf-8-sig"))
                except ValueError as e:
                    log.error("Broken JSON %s: %s", side, e)
                    continue
                if not any(k in extra for k in ("overrides", "meta", "mode", "banner", "layout")):
                    extra = {"overrides": extra}
                body.update({k: v for k, v in extra.items() if k != "input"})
            req = normalize_request(cfg, body)
            jid = db.create_job(req["mode"], req["input"], req["overrides"], req["meta"],
                                req["webhook_url"], req["priority"])
            created.append(jid)
    return created


# ---------------------------------------------------------------- выдача наружу
def base_url(cfg):
    s = cfg["server"]
    if s.get("public_base_url"):
        return s["public_base_url"].rstrip("/")
    host = "127.0.0.1" if s["host"] in ("0.0.0.0", "") else s["host"]
    return f"http://{host}:{s['port']}"


def clip_public(cfg, clip):
    c = dict(clip)
    c["file_url"] = f"{base_url(cfg)}/files/{urllib.parse.quote(c['rel_path'])}"
    c["file_name"] = Path(c["path"]).name
    return c


def run_job(cfg, db, job):
    """Выполнить задачу, записать статус, дернуть webhook. Возвращает итог для n8n."""
    t0 = time.time()
    last = [0.0]

    def progress(frac, text):
        if time.time() - last[0] >= 1.0:
            last[0] = time.time()
            db.set_progress(job["id"], frac * 100, text)

    try:
        clips = process_job(cfg, db, job, progress)
        db.set_progress(job["id"], 100, "done")
        db.finish_job(job["id"], "done", clips_count=len(clips))
    except Exception as e:  # noqa: BLE001
        log.exception("job %s failed", job["id"])
        db.finish_job(job["id"], "failed", error=str(e)[:2000])
        src = Path(str(job["input"]))
        if (cfg["queue"].get("move_processed", True) and src.exists()
                and _inside(src, resolve(cfg["paths"]["input"]))):
            move_with_sidecar(src, resolve(cfg["paths"]["failed"]))
    result = db.get_job(job["id"], with_clips=True)
    result["clips"] = [clip_public(cfg, c) for c in result["clips"]]
    result["elapsed_seconds"] = round(time.time() - t0, 1)
    hook = job.get("webhook_url") or cfg["notify"].get("webhook_url")
    if hook:
        send_webhook(cfg, hook, dict(result, event="job." + result["status"]))
    return result


def send_webhook(cfg, url, payload):
    """POST JSON на webhook (n8n / Make). Подпись HMAC-SHA256 в X-Signature, 3 попытки."""
    import hashlib
    import hmac
    data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "ShortsBot-Automation"}
    secret = (cfg.get("notify") or {}).get("secret") or ""
    if secret:
        headers["X-Signature"] = "sha256=" + hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()
    retries = int((cfg.get("notify") or {}).get("retries", 3) or 1)
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            urllib.request.urlopen(req, timeout=30).read()
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("webhook %s failed (attempt %d): %s", url, attempt + 1, e)
            time.sleep(min(30, 3 * (attempt + 1)))
    return False

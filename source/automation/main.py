#!/usr/bin/env python3
"""
ShortsBot Automation - headless editing module for n8n / Make.
Commands print JSON to stdout (handy for "Execute Command"), logs go to stderr and "ShortsBot Studio/automation/logs".

  python automation/main.py serve                      # HTTP API + queue + auto-scan + auto-cleanup
  python automation/main.py run video.mp4 --mode cut   # process now, print JSON
  python automation/main.py scan [--process]           # queue files from input/ (and process)
  python automation/main.py check                      # check ffmpeg, folders, API key
  python automation/main.py key [--new]                # show / regenerate the API key
  python automation/main.py clips --platform tiktok    # clips not yet published on a platform
  python automation/main.py next --platform tiktok     # take the next clip to publish
  python automation/main.py published <clip_id> --platform tiktok --url https://...
  python automation/main.py archive --status ready     # ZIP of ready clips
  python automation/main.py cleanup --clips published --older-than 7 --cache
"""
import argparse
import json
import logging
import secrets
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from shortsbot import pipeline, storage  # noqa: E402
from shortsbot.config import (ROOT, deep_merge, dotted_to_dict, load_config,  # noqa: E402
                              locate_tools, resolve, save_config)
from shortsbot.db import DB  # noqa: E402

CONFIG_PATH = ROOT / "automation" / "config.json"  # "ShortsBot Studio/automation/" (with its input/output/data/logs)


def out(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2, default=str) + "\n")


def setup_logging(cfg, verbose):
    logs = resolve(cfg["paths"]["logs"])
    logs.mkdir(parents=True, exist_ok=True)
    fmt = "%(asctime)s %(levelname)s %(message)s"
    handlers = [logging.StreamHandler(sys.stderr),
                logging.FileHandler(logs / "automation.log", encoding="utf-8")]
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, format=fmt,
                        handlers=handlers)


def ensure_dirs(cfg):
    P = cfg["paths"]
    for k in ("output", "loops", "banners", "logs", "presets"):
        resolve(P[k]).mkdir(parents=True, exist_ok=True)
    for sub in ("", "cut", "short"):
        (resolve(P["input"]) / sub).mkdir(parents=True, exist_ok=True)


def ensure_api_key(path, force=False):
    """First run: create config.json from config.example.json and generate an API key."""
    path = Path(path)
    example = HERE / "config.example.json"
    if not path.exists() and example.exists():
        import shutil
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(example, path)
    cfg = load_config(path)
    if force or not cfg["server"].get("api_key"):
        key = "sb_" + secrets.token_urlsafe(24)
        save_config({"server": {"api_key": key}}, path)
        return key, True
    return cfg["server"]["api_key"], False


def main():
    ap = argparse.ArgumentParser(description="ShortsBot Automation: 1080x1920 editing for n8n / Make")
    ap.add_argument("--config", help="path to config.json (default: automation/config.json)")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                    help="override a setting, e.g. --set cut.segment_seconds=45")
    ap.add_argument("-v", "--verbose", action="store_true")
    sp = ap.add_subparsers(dest="cmd", required=True)

    sp.add_parser("serve", help="HTTP API for n8n / Make")
    sp.add_parser("check")
    k = sp.add_parser("key", help="show the API key")
    k.add_argument("--new", action="store_true", help="issue a new key (the old one stops working)")

    r = sp.add_parser("run", help="process a file synchronously")
    r.add_argument("input", help="file path or URL")
    r.add_argument("--mode", choices=["cut", "short"])
    r.add_argument("--layout", choices=["stacked", "vertical", "facecam"])
    r.add_argument("--preset", help="preset name from presets/ (as in Studio)")
    r.add_argument("--cam", help="webcam area as frame fractions: x,y,w,h (e.g. 0.73,0.63,0.25,0.33)")
    r.add_argument("--game", help="gameplay area: x,y,w,h (default: whole frame)")
    r.add_argument("--subtitles", choices=["on", "off"])
    r.add_argument("--sub-lang", help="subtitle language: auto, en, ru, uk...")
    r.add_argument("--banner", help="on | off | path to an mp4")
    r.add_argument("--segment", type=float, help="segment length, seconds (cut mode)")
    r.add_argument("--loop", help="specific loop video")
    r.add_argument("--meta", help="JSON metadata (title, tags...) returned with the result")
    r.add_argument("--seed", type=int, help="fix the random seed (debugging)")

    s = sp.add_parser("scan")
    s.add_argument("--process", action="store_true", help="process the queue right away")

    c = sp.add_parser("clips")
    c.add_argument("--platform")
    c.add_argument("--status", default="ready")
    c.add_argument("--limit", type=int, default=50)

    j = sp.add_parser("jobs")
    j.add_argument("--status")
    j.add_argument("--limit", type=int, default=20)

    n = sp.add_parser("next")
    n.add_argument("--platform", required=True)

    pb = sp.add_parser("published")
    pb.add_argument("clip_id")
    pb.add_argument("--platform", required=True)
    pb.add_argument("--url")
    pb.add_argument("--failed", action="store_true", help="mark as a failed attempt")
    pb.add_argument("--error")

    z = sp.add_parser("archive", help="build a ZIP of clips")
    z.add_argument("--ids", help="comma-separated clip ids")
    z.add_argument("--job", help="all clips of a job")
    z.add_argument("--status", help="all clips with a status (ready/published)")
    z.add_argument("--out", help="where to save the .zip (default: automation/data/archives in the app folder)")
    z.add_argument("--no-srt", action="store_true")

    cl = sp.add_parser("cleanup", help="cleanup")
    cl.add_argument("--clips", choices=["all", "published", "ready"])
    cl.add_argument("--older-than", type=float, default=0, help="days (0 = all)")
    cl.add_argument("--cache", action="store_true")
    cl.add_argument("--processed", action="store_true")
    cl.add_argument("--archives", action="store_true")
    cl.add_argument("--logs", action="store_true")
    cl.add_argument("--history", action="store_true")
    cl.add_argument("--retention", action="store_true", help="run the retention rules from the config")

    a = ap.parse_args()
    cfg_path = Path(a.config).resolve() if a.config else CONFIG_PATH
    key, created = ensure_api_key(cfg_path)
    cfg = deep_merge(load_config(cfg_path), dotted_to_dict(a.set))
    missing = locate_tools(cfg)
    if missing:
        sys.stderr.write(f"FFmpeg not found ({', '.join(missing)}). Run install.bat or install FFmpeg "
                         "and add it to PATH.\n")
    setup_logging(cfg, a.verbose)
    ensure_dirs(cfg)

    if a.cmd == "key":
        if a.new:
            key, _ = ensure_api_key(cfg_path, force=True)
        return out({"api_key": key, "header": "X-API-Key", "config": str(cfg_path)})

    if a.cmd == "serve":
        from shortsbot.server import app_spec, serve
        if created:
            logging.info("API key created (header X-API-Key): %s", key)
        app = app_spec("automation", cfg_path, ui_file=None, local=False,
                       auto_scan=True, retention=True)
        return serve(cfg, app)

    if a.cmd == "check":
        res = {"ok": True, "config": str(cfg_path), "api_key_set": bool(key),
               "listen": f"{cfg['server']['host']}:{cfg['server']['port']}",
               "folders": {k: str(resolve(v)) for k, v in cfg["paths"].items()}}
        for tool in ("ffmpeg", "ffprobe"):
            try:
                v = subprocess.run([cfg["ffmpeg"][tool], "-version"], capture_output=True,
                                   text=True).stdout.splitlines()[0]
                res[tool] = v
            except (OSError, IndexError) as e:
                res[tool] = f"NOT FOUND: {e}"
                res["ok"] = False
        res["loops"] = [p.name for p in pipeline.list_videos(cfg["paths"]["loops"])]
        if cfg["layout"]["type"] == "stacked" and not res["loops"]:
            res["warning"] = "No loop videos in loops/ - the stacked layout will not work"
        return out(res)

    db = DB(cfg)

    if a.cmd == "run":
        body = {"input": a.input}
        if a.preset:
            body["preset"] = a.preset
        for k2, v in (("mode", a.mode), ("layout", a.layout), ("segment_seconds", a.segment),
                      ("loop_file", a.loop)):
            if v is not None:
                body[k2] = v
        if a.banner:
            body["banner"] = {"on": True, "off": False}.get(a.banner.lower(), a.banner)
        for k2, raw in (("cam", a.cam), ("game", a.game)):
            if raw:
                x, y, w, h = (float(v) for v in raw.split(","))
                body[k2] = {"x": x, "y": y, "w": w, "h": h}
        if a.subtitles:
            body["subtitles"] = a.subtitles == "on"
        if a.sub_lang:
            body["subtitles_language"] = a.sub_lang
        meta = json.loads(a.meta) if a.meta else {}
        if a.seed is not None:
            meta["seed"] = a.seed
        body["meta"] = meta
        req = pipeline.normalize_request(cfg, body)
        src = pipeline.resolve_input(cfg, req["input"])
        jid = db.create_job(req["mode"], src, req["overrides"], req["meta"], status="processing")
        res = pipeline.run_job(cfg, db, db.get_job(jid))
        out(res)
        return 0 if res["status"] == "done" else 1

    if a.cmd == "scan":
        queued = pipeline.scan_input(cfg, db)
        results = []
        if a.process:
            while True:
                job = db.claim_next_job()
                if not job:
                    break
                results.append(pipeline.run_job(cfg, db, job))
        return out({"queued": queued, "results": results})

    if a.cmd == "clips":
        return out([pipeline.clip_public(cfg, c) for c in
                    db.list_clips(status=a.status, platform=a.platform, limit=a.limit)])
    if a.cmd == "jobs":
        return out(db.list_jobs(a.status, a.limit))
    if a.cmd == "next":
        q = cfg["queue"]
        clip = db.claim_clip(a.platform, float(q["claim_timeout_minutes"]),
                             int(q["max_publish_attempts"]))
        return out(dict(pipeline.clip_public(cfg, clip), empty=False) if clip else {"empty": True})
    if a.cmd == "published":
        db.mark_post(a.clip_id, a.platform, "failed" if a.failed else "published", a.url, a.error)
        need = set(cfg["queue"].get("platforms") or [])
        if not a.failed and need and need <= db.published_platforms(a.clip_id):
            db.set_clip_status(a.clip_id, "published")
        return out(db.get_clip(a.clip_id))
    if a.cmd == "archive":
        ids = [x for x in (a.ids or "").split(",") if x]
        if a.job:
            ids += [c["id"] for c in db.list_clips(job_id=a.job, limit=10000) if c["status"] != "deleted"]
        if a.status:
            ids += [c["id"] for c in db.list_clips(status=a.status, limit=10000)]
        return out(storage.build_zip(cfg, db, list(dict.fromkeys(ids)), dest=a.out,
                                     include_srt=not a.no_srt))
    if a.cmd == "cleanup":
        if a.retention:
            return out(storage.retention_run(cfg, db))
        return out(storage.cleanup(cfg, db, {
            "clips": a.clips, "older_than_days": a.older_than, "cache": a.cache,
            "processed": a.processed, "failed": a.processed, "archives": a.archives,
            "logs": a.logs, "history": a.history, "recycle": False}))
    return None


if __name__ == "__main__":
    sys.exit(main() or 0)

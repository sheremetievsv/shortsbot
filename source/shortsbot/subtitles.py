"""Субтитры: распознавание речи (faster-whisper, локально) -> ASS в стиле TikTok (+ .srt)."""
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
from pathlib import Path

from .config import resolve

log = logging.getLogger("shortsbot")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
for _n in ("httpx", "huggingface_hub", "faster_whisper"):
    logging.getLogger(_n).setLevel(logging.WARNING)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_model_lock = threading.Lock()
_models = {}


class SubtitleError(RuntimeError):
    pass


def available():
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _model(sc):
    key = (sc.get("model", "small"), sc.get("device", "cpu"), sc.get("compute_type", "int8"))
    with _model_lock:
        if key not in _models:
            try:
                from faster_whisper import WhisperModel
            except ImportError as e:
                raise SubtitleError("Subtitles need faster-whisper: "
                                    "python -m pip install faster-whisper") from e
            log.info("loading whisper model %s (downloaded from the internet the first time)...", key[0])
            _models[key] = WhisperModel(key[0], device=key[1], compute_type=key[2])
        return _models[key]


def transcribe(cfg, src, start, end, progress=None):
    """Слова [{w, s, e}] с абсолютным временем исходника в диапазоне [start, end]. Кэшируется."""
    sc = cfg["subtitles"]
    st = Path(src).stat()
    key = hashlib.sha1(json.dumps([str(src), st.st_mtime, st.st_size, round(start, 2), round(end, 2),
                                   sc.get("model"), sc.get("language")]).encode()).hexdigest()[:20]
    cache = resolve(cfg["paths"].get("transcripts", "data/transcripts")) / f"{key}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))

    # звук -> 16 кГц моно float32 через ffmpeg (без PyAV — меньше проблем с версиями)
    r = subprocess.run([cfg["ffmpeg"]["ffmpeg"], "-hide_banner", "-loglevel", "error",
                        "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src),
                        "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                       capture_output=True, creationflags=_NO_WINDOW)
    if r.returncode != 0 or not r.stdout:
        raise SubtitleError("Could not extract audio for subtitles: "
                            + r.stderr.decode("utf-8", "replace")[-300:])
    import numpy as np
    audio = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    model = _model(sc)
    lang = sc.get("language") or "auto"
    segments, info = model.transcribe(audio, language=None if lang == "auto" else lang,
                                      word_timestamps=True, vad_filter=True, beam_size=5)
    words, total = [], max(1e-3, end - start)
    for seg in segments:
        for w in seg.words or []:
            txt = w.word.strip()
            if txt:
                words.append({"w": txt, "s": round(start + w.start, 3), "e": round(start + w.end, 3)})
        if progress:
            progress(min(1.0, seg.end / total))
    log.info("recognized %d words (language %s)", len(words), getattr(info, "language", "?"))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
    return words


def clip_words(words, start, dur, speed, D):
    """Слова клипа во времени готового ролика (до вставки баннера)."""
    out = []
    for w in words:
        if w["e"] <= start or w["s"] >= start + dur:
            continue
        s = max(0.0, (w["s"] - start) / speed)
        e = min(D, (w["e"] - start) / speed)
        if e - s > 0.01:
            out.append({"w": w["w"], "s": s, "e": e})
    return out


def group_lines(words, per_line=3, max_chars=20):
    lines, cur = [], []
    for w in words:
        gap = cur and (w["s"] - cur[-1]["e"] > 0.7)
        long_ = cur and (len(" ".join(x["w"] for x in cur + [w])) > max_chars)
        if cur and (len(cur) >= per_line or gap or long_):
            lines.append(cur)
            cur = []
        cur.append(w)
        if re.search(r"[.!?…]$", w["w"]):
            lines.append(cur)
            cur = []
    if cur:
        lines.append(cur)
    return lines


def _ass_color(hexstr):
    h = (hexstr or "#FFFFFF").lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def _ts(t):
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _esc(t):
    return t.replace("\\", "").replace("{", "(").replace("}", ")")


def build_ass(sc, words, W, H, path):
    up = sc.get("uppercase", True)
    tx = (lambda s: s.upper()) if up else (lambda s: s)
    hi = _ass_color(sc.get("highlight_color"))
    base = _ass_color(sc.get("color"))
    y = int(H * float(sc.get("position", 0.5)))
    head = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {W}\nPlayResY: {H}\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Main,{sc.get('font', 'Arial Black')},{int(sc.get('font_size', 78))},{base},{hi},"
        f"{_ass_color(sc.get('outline_color', '#000000'))},&H80000000,-1,0,0,0,100,100,0,0,1,"
        f"{float(sc.get('outline', 6)):.1f},{float(sc.get('shadow', 2)):.1f},5,60,60,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    ev = []
    lines = group_lines(words, int(sc.get("words_per_line", 3)), int(sc.get("max_chars", 20)))
    for li, line in enumerate(lines):
        nxt = lines[li + 1][0]["s"] if li + 1 < len(lines) else None
        end_line = line[-1]["e"]
        if nxt is not None and nxt - end_line < 0.35:
            end_line = nxt
        pos = f"{{\\an5\\pos({W // 2},{y})}}"
        if sc.get("style", "karaoke") == "karaoke":
            for i, w in enumerate(line):
                s = w["s"]
                e = line[i + 1]["s"] if i + 1 < len(line) else end_line
                parts = [(f"{{\\c{hi}}}" + _esc(tx(x["w"])) + f"{{\\c{base}}}") if j == i
                         else _esc(tx(x["w"])) for j, x in enumerate(line)]
                ev.append(f"Dialogue: 0,{_ts(s)},{_ts(max(e, s + 0.05))},Main,,0,0,0,,{pos}{' '.join(parts)}")
        else:
            text = " ".join(_esc(tx(x["w"])) for x in line)
            ev.append(f"Dialogue: 0,{_ts(line[0]['s'])},{_ts(end_line)},Main,,0,0,0,,{pos}{text}")
    Path(path).write_text(head + "\n".join(ev) + "\n", encoding="utf-8-sig")
    return len(lines)


def shift_for_banner(words, banner_at, banner_dur):
    """Для .srt: после точки баннера время сдвигается на длину баннера."""
    if banner_at is None:
        return words
    return [dict(w, s=w["s"] + (banner_dur if w["s"] >= banner_at else 0),
                 e=w["e"] + (banner_dur if w["s"] >= banner_at else 0)) for w in words]


def build_srt(sc, words, path):
    def ts(t):
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    out = []
    for i, line in enumerate(group_lines(words, max(4, int(sc.get("words_per_line", 3)) * 2), 42), 1):
        out.append(f"{i}\n{ts(line[0]['s'])} --> {ts(line[-1]['e'])}\n{' '.join(w['w'] for w in line)}\n")
    Path(path).write_text("\n".join(out), encoding="utf-8")

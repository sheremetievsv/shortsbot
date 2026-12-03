"""Загрузка конфига: config.json поверх DEFAULTS, плюс переопределения на уровне задачи."""
import copy
import json
import sys
from pathlib import Path

# ROOT = the "ShortsBot Studio" app folder: your videos, clips, presets and settings live here.
#   portable build: ShortsBot Studio\app\shortsbot (+ runtime\ with Python) -> ROOT = ShortsBot Studio\
#   from source:    <repo>\source\shortsbot -> ROOT = <repo>\ShortsBot Studio (same data as the built app)
FROZEN = bool(getattr(sys, "frozen", False))
SOURCE = Path(__file__).resolve().parent.parent  # ...\source  or  ...\ShortsBot Studio\app
PORTABLE = (SOURCE.parent / "runtime" / "pythonw.exe").is_file()
if FROZEN:
    ROOT = Path(sys.executable).resolve().parent
elif PORTABLE:
    ROOT = SOURCE.parent
else:
    ROOT = SOURCE.parent / "ShortsBot Studio"
BUNDLE = Path(getattr(sys, "_MEIPASS", SOURCE))
CONFIG_PATH = ROOT / "config.json"

DEFAULTS = {
    "paths": {
        "input": "input",            # input/cut  -> режим нарезки, input/short -> режим готового ролика
        "output": "output",
        "loops": "loops",            # папка с «залипательными» видео для нижней части
        "banners": "banners",
        "library": "library",        # библиотека интерфейса (загрузки, скачивания по ссылке)
        "presets": "presets",
        "thumbs": "data/thumbs",
        "transcripts": "data/transcripts",
        "processed": "input/_done",  # куда переносить обработанные исходники
        "failed": "input/_failed",
        "logs": "logs",
        "db": "data/shorts.db",
        "tmp": "data/tmp",
        "archives": "data/archives",
    },
    "ffmpeg": {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe", "timeout_seconds": 3600},
    "video": {
        "width": 1080, "height": 1920, "fps": 30,
        "codec": "libx264",          # или h264_nvenc (NVIDIA)
        "preset": "veryfast",
        "audio_bitrate": "160k",
        "max_bitrate": "12M",
    },
    "mode": "cut",                   # cut | short (по умолчанию, если не указан в задаче/папке)
    "cut": {
        "segment_seconds": 60,       # длина каждого куска
        "start_offset": 0,           # пропустить N секунд в начале исходника
        "end_trim": 0,               # отрезать N секунд в конце исходника
        "min_last_segment": 15,      # хвост короче этого...
        "merge_short_last": True,    # ...приклеить к предыдущему куску (False = выбросить)
        "max_segments": 0,           # 0 = без ограничения
    },
    "short": {"max_duration": 0},    # 0 = без обрезки
    "layout": {
        "type": "stacked",           # stacked (видео+залипалка) | vertical | facecam (вебка+геймплей)
        "facecam": {
            # прямоугольники в долях кадра исходника (0..1): x, y — левый верхний угол
            "cam": {"x": 0.0, "y": 0.0, "w": 0.3, "h": 0.3},
            "game": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
            "cam_ratio": 0.35,       # доля высоты 1920 под вебку
            "cam_position": "top",   # top | bottom
            "cam_fit": "crop",       # crop | fit
            "game_fit": "blur",      # blur (вебка+игра вплотную по центру, сверху/снизу размытый фон) | crop | fit
        },
        "stacked": {
            "top_ratio": 0.5,        # доля высоты под основное видео
            "top_fit": "crop",       # crop (заполнить) | fit (вписать с полями)
            "loop_position": "bottom",  # bottom | top
        },
        "vertical": {"fit": "blur"},  # blur (размытый фон) | crop | pad
    },
    "loop_video": {
        "selection": "random",       # random | sequential | fixed
        "file": "",                  # для fixed — конкретный файл
        "files": [],                 # для random/sequential — из каких выбирать ([] = все из папки)
        "random_start": True,        # случайная точка старта внутри залипалки
    },
    "banner": {
        "enabled": False,
        "selection": "random",       # random | fixed
        "file": "",                  # для fixed — конкретный баннер
        "files": [],                 # для random — из каких выбирать ([] = все из папки)
        "path": "banners",           # папка (или файл) с баннерами
        "at": "50%",                 # "50%" | секунды (число) | "middle"
        "mode": "overlay",           # overlay (по центру поверх стоп-кадра) | fullscreen
        "width_ratio": 0.9,          # ширина баннера в режиме overlay
        "use_audio": True,           # звук баннера (False = тишина во время паузы)
        "volume": 1.0,
        "max_seconds": 0,            # 0 = весь баннер
        "min_clip_seconds": 8,       # не вставлять баннер в ролики короче
        "chroma": {                  # хромакей: убрать зелёный фон баннера
            "enabled": False,
            "color": "#00FF00",
            "similarity": 0.25,      # насколько похожие оттенки убирать (больше = агрессивнее)
            "blend": 0.08,           # мягкость края
            "despill": True,         # убрать зелёный ореол по краям
        },
    },
    "subtitles": {
        "enabled": False,
        "model": "small",            # tiny | base | small | medium | large-v3 (точнее = медленнее)
        "language": "auto",          # auto | ru | uk | en | ...
        "device": "cpu",             # cpu | cuda
        "compute_type": "int8",
        "style": "karaoke",          # karaoke (подсветка текущего слова) | simple
        "words_per_line": 3,
        "max_chars": 20,
        "uppercase": True,
        "font": "Arial Black",
        "fonts_dir": "C:/Windows/Fonts",
        "font_size": 78,
        "color": "#FFFFFF",
        "highlight_color": "#FFE600",
        "outline_color": "#000000",
        "outline": 6,
        "shadow": 2,
        "position": 0.5,             # вертикальная позиция центра строки (0 = верх, 1 = низ)
        "save_srt": True,            # сохранить .srt рядом с клипом
    },
    "uniqueness": {
        "enabled": True,
        "zoom": [1.01, 1.05],
        "brightness": [-0.025, 0.025],
        "contrast": [0.97, 1.04],
        "saturation": [0.95, 1.08],
        "gamma": [0.97, 1.03],
        "hue_degrees": [-3, 3],
        "noise": [0, 3],
        "speed": [1.0, 1.03],
        "pitch": [0.985, 1.015],
        "volume_db": [-1.0, 1.0],
        "crf": [20, 23],
        "mirror_chance": 0.0,
        "strip_metadata": True,
    },
    "server": {
        "host": "127.0.0.1",
        "port": 8787,
        "workers": 1,
        "api_key": "",
        "public_base_url": "",       # напр. http://host.docker.internal:8787 (для file_url в ответах)
    },
    "queue": {
        "auto_scan_seconds": 30,     # 0 = не сканировать input/ автоматически
        "move_processed": True,
        "platforms": ["tiktok", "youtube"],
        "claim_timeout_minutes": 60,
        "max_publish_attempts": 3,
        "delete_file_when_published": False,
    },
    "notify": {
        "webhook_url": "",           # n8n / Make webhook: POST при завершении задачи
        "secret": "",                # если задан — подпись HMAC-SHA256 тела в заголовке X-Signature
        "retries": 3,
    },
    "retention": {                   # автоочистка (0 = выключено)
        "clips_days": 0,             # удалять готовые клипы старше N дней
        "published_days": 0,         # удалять опубликованные клипы старше N дней
        "processed_days": 0,         # удалять обработанные исходники (input/_done) старше N дней
        "cache_days": 14,            # превью, транскрипты, временные файлы
        "archives_hours": 6,         # временные ZIP-архивы
        "logs_days": 30,
        "jobs_days": 0,              # удалять записи задач (история) старше N дней
        "check_every_minutes": 60,
    },
    "storage": {
        "use_recycle_bin": True,     # Windows: удалять в Корзину (можно восстановить)
    },
}


def deep_merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_config(path=None):
    path = Path(path) if path else CONFIG_PATH
    user = {}
    if path.exists():
        with open(path, "r", encoding="utf-8-sig") as f:
            user = json.load(f)
    return deep_merge(DEFAULTS, user)


def save_config(updates, path=None):
    """Слить updates в config.json (то, что задал пользователь) и записать."""
    path = Path(path) if path else CONFIG_PATH
    user = {}
    if path.exists():
        with open(path, "r", encoding="utf-8-sig") as f:
            user = json.load(f)
    user = deep_merge(user, updates)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(user, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return user


def resolve(p):
    """Путь из конфига: абсолютный или относительно корня проекта."""
    p = Path(str(p))
    return p if p.is_absolute() else (ROOT / p)


def locate_tools(cfg):
    """Найти ffmpeg/ffprobe, даже если их нет в PATH (типично сразу после установки через winget).
    Возвращает список недостающих инструментов."""
    import glob
    import os
    import shutil
    missing = []
    for tool in ("ffmpeg", "ffprobe"):
        cur = cfg["ffmpeg"].get(tool) or tool
        bundled = ROOT / "ffmpeg" / f"{tool}.exe"  # FFmpeg shipped with the standalone build
        if cur == tool and bundled.is_file():
            cfg["ffmpeg"][tool] = str(bundled)
            continue
        if shutil.which(cur) or Path(cur).is_file():
            continue
        cands = []
        la = os.environ.get("LOCALAPPDATA", "")
        if la:
            cands.append(Path(la) / "Microsoft" / "WinGet" / "Links" / f"{tool}.exe")
            cands += [Path(p) for p in glob.glob(str(Path(la) / "Microsoft" / "WinGet" / "Packages"
                                                     / "*FFmpeg*" / "**" / "bin" / f"{tool}.exe"),
                                                 recursive=True)]
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), r"C:\ffmpeg"):
            cands += [Path(base) / "ffmpeg" / "bin" / f"{tool}.exe", Path(base) / "bin" / f"{tool}.exe"]
        found = next((c for c in cands if c.is_file()), None)
        if found:
            cfg["ffmpeg"][tool] = str(found)
        else:
            missing.append(tool)
    return missing


def parse_value(raw):
    """--set key=value: пытаемся как JSON (true/12/[..]), иначе строка."""
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return raw


def dotted_to_dict(pairs):
    """["banner.enabled=false", "cut.segment_seconds=45"] -> вложенный dict."""
    out = {}
    for pair in pairs or []:
        key, _, raw = pair.partition("=")
        cur = out
        parts = key.strip().split(".")
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        cur[parts[-1]] = parse_value(raw)
    return out

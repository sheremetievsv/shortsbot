"""FFprobe / FFmpeg: анализ файлов и сборка одной команды на один клип."""
import json
import math
import subprocess

AR = 44100  # частота дискретизации на выходе
AFMT = f"aformat=sample_fmts=fltp:sample_rates={AR}:channel_layouts=stereo"

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class FFmpegError(RuntimeError):
    pass


def probe(cfg, path):
    """Длительность, наличие аудио, размеры видео."""
    cmd = [cfg["ffmpeg"]["ffprobe"], "-v", "error", "-show_entries",
           "format=duration:stream=codec_type,width,height,duration",
           "-of", "json", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=_NO_WINDOW)
    if r.returncode != 0:
        raise FFmpegError(f"ffprobe failed for {path}: {r.stderr.strip()[:500]}")
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    dur = data.get("format", {}).get("duration") or (v or {}).get("duration")
    if v is None or dur in (None, "N/A"):
        raise FFmpegError(f"No video stream / duration in {path}")
    return {
        "duration": float(dur),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "width": int(v.get("width") or 0),
        "height": int(v.get("height") or 0),
    }


def _even(x):
    return max(2, int(round(x / 2.0)) * 2)


def _f(x):
    return f"{x:.4f}"


def _cover(w, h, zoom=1.0, ox=0.5, oy=0.5):
    """Заполнить w×h с обрезкой; zoom>1 + смещение кропа = микро-уникализация."""
    return (f"scale={_even(w * zoom)}:{_even(h * zoom)}:force_original_aspect_ratio=increase,"
            f"crop={w}:{h}:(iw-{w})*{ox:.3f}:(ih-{h})*{oy:.3f}")


def _fit(w, h):
    return (f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black")


def _block(src, out, rect, w, h, fit, zoom, ox, oy):
    """Вырезать область rect из кадра и уложить в блок w×h:
    crop — заполнить с обрезкой; fit — целиком с чёрными полями;
    blur — целиком, а пустые поля заполнены размытой копией этой же области."""
    crop = _crop_rect(rect)
    if fit == "crop":
        return [f"[{src}]{crop},{_cover(w, h, zoom, ox, oy)},setsar=1[{out}]"]
    if fit == "fit":
        return [f"[{src}]{crop},{_fit(w, h)},setsar=1[{out}]"]
    bw, bh = _even(w / 8), _even(h / 8)
    z = max(1.0, zoom)
    return [
        f"[{src}]{crop},split=2[{out}_a][{out}_b]",
        f"[{out}_a]{_cover(bw, bh)},boxblur=10:2,eq=brightness=-0.06,scale={w}:{h},setsar=1[{out}_bg]",
        f"[{out}_b]scale={_even(w * z)}:{_even(h * z)}:force_original_aspect_ratio=decrease:"
        f"force_divisible_by=2,setsar=1[{out}_fg]",
        f"[{out}_bg][{out}_fg]overlay=x=(main_w-overlay_w)/2:y=(main_h-overlay_h)/2[{out}]",
    ]


def chroma_filter(ck):
    """Хромакей баннера: убрать зелёный/синий фон -> прозрачность (yuva420p)."""
    if not ck or not ck.get("enabled"):
        return ""
    h = str(ck.get("color") or "#00FF00").lstrip("#")
    if len(h) != 6:
        h = "00FF00"
    sim = min(max(float(ck.get("similarity", 0.25)), 0.01), 1.0)
    blend = min(max(float(ck.get("blend", 0.08)), 0.0), 1.0)
    f = f"chromakey=color=0x{h.upper()}:similarity={sim:.3f}:blend={blend:.3f}"
    if ck.get("despill", True):
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        f += f",format=gbrap,despill=type={'blue' if b > g else 'green'}:mix=0.6:expand=0.1"
    return f + ",format=yuva420p"


def _rect(r):
    """Нормализовать прямоугольник в долях кадра: в пределах 0..1, минимум 2%."""
    r = r or {}
    x = min(max(float(r.get("x", 0)), 0.0), 0.98)
    y = min(max(float(r.get("y", 0)), 0.0), 0.98)
    w = min(max(float(r.get("w", 1)), 0.02), 1.0 - x)
    h = min(max(float(r.get("h", 1)), 0.02), 1.0 - y)
    return x, y, w, h


def _crop_rect(r):
    x, y, w, h = r
    return (f"crop=w='trunc(iw*{w:.4f}/2)*2':h='trunc(ih*{h:.4f}/2)*2':"
            f"x='trunc(iw*{x:.4f})':y='trunc(ih*{y:.4f})'")


def ff_path(p):
    """Путь для опций фильтров FFmpeg на Windows: C:/dir/file с экранированным двоеточием."""
    return str(p).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def frame_round(t, fps):
    return math.floor(t * fps + 1e-6) / fps


def build_command(cfg, clip, out_path):
    """
    clip = {
      main, start, src_dur, has_audio, layout, layout_cfg,
      loop (path|None), loop_offset,
      banner (dict path,dur,has_audio|None), banner_cfg,
      p (параметры уникализации)
    }
    Возвращает (cmd, info) — info: итоговые длительности.
    """
    V = cfg["video"]
    W, H, FPS = int(V["width"]), int(V["height"]), int(V["fps"])
    p = clip["p"]
    speed = p["speed"]
    D = frame_round(clip["src_dur"] / speed, FPS)   # длина основного контента на выходе

    cmd = [cfg["ffmpeg"]["ffmpeg"], "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-ss", f"{clip['start']:.3f}", "-t", f"{clip['src_dur']:.3f}", "-i", str(clip["main"])]
    n_in = 1
    loop_idx = banner_idx = None
    if clip["layout"] == "stacked":
        cmd += ["-stream_loop", "-1", "-ss", f"{clip['loop_offset']:.3f}", "-i", str(clip["loop"])]
        loop_idx, n_in = n_in, n_in + 1
    if clip.get("banner"):
        cmd += ["-i", str(clip["banner"]["path"])]
        banner_idx = n_in

    fl = []
    # ---- основное видео: таймкоды, скорость, fps, ровно D секунд
    pts = "setpts=PTS-STARTPTS" + (f",setpts=PTS/{speed:.5f}" if abs(speed - 1) > 1e-4 else "")
    mirror = ",hflip" if p.get("mirror") else ""
    main_pre = f"[0:v]{pts},fps={FPS}{mirror},tpad=stop_mode=clone:stop_duration=2,trim=duration={_f(D)}"

    lc = clip["layout_cfg"]
    if clip["layout"] == "stacked":
        ht = _even(H * float(lc.get("top_ratio", 0.5)))
        hb = H - ht
        top = (_cover(W, ht, p["zoom"], p["ox"], p["oy"]) if lc.get("top_fit", "crop") == "crop"
               else _fit(W, ht))
        fl.append(f"{main_pre},{top},setsar=1[mv]")
        fl.append(f"[{loop_idx}:v]setpts=PTS-STARTPTS,fps={FPS},"
                  f"{_cover(W, hb, 1.0, p['loop_ox'], p['loop_oy'])},setsar=1,trim=duration={_f(D)}[lv]")
        order = "[lv][mv]" if lc.get("loop_position") == "top" else "[mv][lv]"
        fl.append(f"{order}vstack=inputs=2:shortest=1[base]")
    elif clip["layout"] == "facecam":
        hc = _even(H * float(lc.get("cam_ratio", 0.35)))
        hg = H - hc
        cam, game = _rect(lc.get("cam")), _rect(lc.get("game"))
        cam_fit = "fit" if lc.get("cam_fit") == "fit" else "crop"
        game_fit = lc.get("game_fit", "blur")
        order = "[gv][cv]" if lc.get("cam_position") == "bottom" else "[cv][gv]"
        # высота игры по ширине 1080 с её родными пропорциями
        sw, sh = clip.get("src_w") or 1920, clip.get("src_h") or 1080
        hgame = _even(W * (game[3] * sh) / (game[2] * sw))
        if game_fit == "blur" and hc + hgame <= H:
            # вебка и игра склеены вплотную, стопка по центру, сверху/снизу — размытая игра
            y = _even((H - hc - hgame) / 2)
            fl.append(f"{main_pre},split=3[c0][g0][b0]")
            fl.append(f"[b0]{_crop_rect(game)},{_cover(_even(W / 8), _even(H / 8))},boxblur=10:2,"
                      f"eq=brightness=-0.08,scale={W}:{H},setsar=1[fbg]")
            fl += _block("c0", "cv", cam, W, hc, cam_fit, p["zoom"], 0.5, 0.5)
            fl.append(f"[g0]{_crop_rect(game)},{_cover(W, hgame, p['zoom'], p['ox'], p['oy'])},setsar=1[gv]")
            fl.append(f"{order}vstack=inputs=2[stk]")
            fl.append(f"[fbg][stk]overlay=x=0:y={y}[base]")
        else:
            fl.append(f"{main_pre},split=2[c0][g0]")
            fl += _block("c0", "cv", cam, W, hc, cam_fit, p["zoom"], 0.5, 0.5)
            fl += _block("g0", "gv", game, W, hg, game_fit, p["zoom"], p["ox"], p["oy"])
            fl.append(f"{order}vstack=inputs=2[base]")
    else:
        fit = lc.get("fit", "blur")
        if fit == "crop":
            fl.append(f"{main_pre},{_cover(W, H, p['zoom'], p['ox'], p['oy'])},setsar=1[base]")
        elif fit == "pad":
            fl.append(f"{main_pre},{_fit(W, H)},setsar=1[base]")
        else:  # blur
            bw, bh = _even(W / 8), _even(H / 8)
            fl.append(f"{main_pre},split=2[bga][fga]")
            fl.append(f"[bga]{_cover(bw, bh)},boxblur=10:2,scale={W}:{H},setsar=1[bg]")
            fl.append(f"[fga]scale={_even(W * p['zoom'])}:{_even(H * p['zoom'])}:"
                      f"force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1[fg]")
            fl.append("[bg][fg]overlay=x=(main_w-overlay_w)/2:y=(main_h-overlay_h)/2[base]")

    # ---- цвет / шум (уникализация) — на весь кадр, баннер не трогаем
    post = []
    if p.get("color"):
        c = p["color"]
        post.append(f"eq=brightness={c['brightness']:.4f}:contrast={c['contrast']:.4f}:"
                    f"saturation={c['saturation']:.4f}:gamma={c['gamma']:.4f}")
        if abs(c["hue"]) > 0.05:
            post.append(f"hue=h={c['hue']:.2f}")
    if p.get("noise", 0) >= 1:
        post.append(f"noise=alls={int(p['noise'])}:allf=t")
    if clip.get("subs"):
        sub = f"subtitles=filename='{ff_path(clip['subs'])}'"
        if clip.get("fonts_dir"):
            sub += f":fontsdir='{ff_path(clip['fonts_dir'])}'"
        post.append(sub)
    post.append("setsar=1,format=yuv420p")
    fl.append(f"[base]{','.join(post)}[vb]")

    # ---- основное аудио: скорость+тон, громкость, ровно D секунд
    if clip["has_audio"]:
        a = ["asetpts=PTS-STARTPTS", f"aresample={AR}"]
        pitch = p["pitch"]
        if abs(pitch - 1) > 1e-4:
            a += [f"asetrate={round(AR * pitch)}", f"aresample={AR}"]
        tempo = speed / pitch
        if abs(tempo - 1) > 1e-4:
            a.append(f"atempo={tempo:.5f}")
        if abs(p["volume_db"]) > 0.01:
            a.append(f"volume={p['volume_db']:.2f}dB")
        a += [AFMT, "apad", f"atrim=0:{_f(D)}", "asetpts=PTS-STARTPTS"]
        fl.append(f"[0:a]{','.join(a)}[ab]")
    else:
        fl.append(f"anullsrc=channel_layout=stereo:sample_rate={AR},atrim=0:{_f(D)},{AFMT}[ab]")

    total = D
    banner_at = None
    if clip.get("banner"):
        bcfg = clip["banner_cfg"]
        B = clip["banner"]["dur"]
        T = clip["banner"]["at"]
        total = D + B
        banner_at = T
        # Пауза = стоп-кадр в точке T длиной B. Звук основного видео режется ровно в T,
        # между частями вставляется аудио баннера длиной B -> рассинхрона нет.
        fl.append("[vb]split=2[vp0][vq0]")
        fl.append(f"[vp0]trim=end={_f(T)},setpts=PTS-STARTPTS,"
                  f"tpad=stop_mode=clone:stop_duration={_f(B)}[vp1]")
        fl.append(f"[vq0]trim=start={_f(T)},setpts=PTS-STARTPTS[vq1]")
        key = chroma_filter(bcfg.get("chroma"))
        if bcfg.get("mode") == "fullscreen":
            # с хромакеем фон должен просвечивать — без чёрных полей
            bscale = (f"scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2"
                      if key else _fit(W, H))
        else:
            bw = _even(W * float(bcfg.get("width_ratio", 0.9)))
            bscale = f"scale={bw}:{_even(H * 0.9)}:force_original_aspect_ratio=decrease:force_divisible_by=2"
        fl.append(f"[{banner_idx}:v]setpts=PTS-STARTPTS,fps={FPS},{key + ',' if key else ''}"
                  f"{bscale},setsar=1,trim=duration={_f(B)},setpts=PTS-STARTPTS+{_f(T)}/TB[bn]")
        fl.append(f"[vp1][bn]overlay=x=(main_w-overlay_w)/2:y=(main_h-overlay_h)/2:"
                  f"eof_action=pass:repeatlast=0:enable='between(t,{_f(T)},{_f(T + B)})',"
                  f"format=yuv420p[vp2]")
        fl.append("[vp2][vq1]concat=n=2:v=1:a=0[vout]")
        fl.append("[ab]asplit=2[ap0][aq0]")
        fl.append(f"[ap0]atrim=end={_f(T)},asetpts=PTS-STARTPTS[ap1]")
        fl.append(f"[aq0]atrim=start={_f(T)},asetpts=PTS-STARTPTS[aq1]")
        if clip["banner"]["has_audio"] and bcfg.get("use_audio", True):
            fl.append(f"[{banner_idx}:a]asetpts=PTS-STARTPTS,aresample={AR},"
                      f"volume={float(bcfg.get('volume', 1.0)):.3f},{AFMT},apad,"
                      f"atrim=0:{_f(B)},asetpts=PTS-STARTPTS[abn]")
        else:
            fl.append(f"anullsrc=channel_layout=stereo:sample_rate={AR},atrim=0:{_f(B)},{AFMT}[abn]")
        fl.append("[ap1][abn][aq1]concat=n=3:v=0:a=1[aout]")
        vout, aout = "[vout]", "[aout]"
    else:
        vout, aout = "[vb]", "[ab]"

    cmd += ["-filter_complex", ";".join(fl), "-map", vout, "-map", aout,
            "-t", _f(total + 0.02)]

    codec = V.get("codec", "libx264")
    crf = str(int(p["crf"]))
    if codec == "libx264":
        cmd += ["-c:v", "libx264", "-preset", V.get("preset", "veryfast"), "-crf", crf,
                "-profile:v", "high", "-maxrate", V.get("max_bitrate", "12M"),
                "-bufsize", V.get("max_bitrate", "12M")]
    elif "nvenc" in codec:
        cmd += ["-c:v", codec, "-preset", "p5", "-rc", "vbr", "-cq", crf,
                "-maxrate", V.get("max_bitrate", "12M"), "-bufsize", V.get("max_bitrate", "12M")]
    else:
        cmd += ["-c:v", codec]
    cmd += ["-pix_fmt", "yuv420p", "-r", str(FPS), "-g", str(FPS * 2),
            "-c:a", "aac", "-b:a", V.get("audio_bitrate", "160k"), "-ar", str(AR), "-ac", "2",
            "-movflags", "+faststart"]
    if p.get("strip_metadata", True):
        cmd += ["-map_metadata", "-1", "-map_chapters", "-1",
                "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact"]
        if codec in ("libx264", "h264_nvenc"):
            cmd += ["-bsf:v", "filter_units=remove_types=6"]  # убрать SEI с подписью энкодера
    cmd += ["-f", "mp4", str(out_path)]
    return cmd, {"duration": round(total, 3), "content_duration": round(D, 3),
                 "banner_at": None if banner_at is None else round(banner_at, 3)}


def run(cfg, cmd, log_path=None, on_progress=None, total=None):
    if on_progress and total:
        return _run_progress(cfg, cmd, log_path, on_progress, total)
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=float(cfg["ffmpeg"].get("timeout_seconds", 3600)),
                       creationflags=_NO_WINDOW)
    if log_path is not None and (r.returncode != 0 or r.stderr.strip()):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(subprocess.list2cmdline(cmd) + "\n\n" + r.stderr, encoding="utf-8")
    if r.returncode != 0:
        raise FFmpegError(f"ffmpeg exit {r.returncode}: {r.stderr.strip()[-800:]}")


def _run_progress(cfg, cmd, log_path, on_progress, total):
    """Как run(), но читает -progress и сообщает долю 0..1."""
    import tempfile
    import time
    cmd = cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:]
    timeout = float(cfg["ffmpeg"].get("timeout_seconds", 3600))
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as err:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True,
                             encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
        t0 = time.time()
        for line in p.stdout:
            if line.startswith("out_time_us="):
                try:
                    on_progress(min(1.0, int(line.split("=")[1]) / 1e6 / total))
                except ValueError:
                    pass
            if time.time() - t0 > timeout:
                p.kill()
                break
        p.wait()
        err.seek(0)
        stderr = err.read()
    if log_path is not None and (p.returncode != 0 or stderr.strip()):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(subprocess.list2cmdline(cmd) + "\n\n" + stderr, encoding="utf-8")
    if p.returncode != 0:
        raise FFmpegError(f"ffmpeg exit {p.returncode}: {stderr.strip()[-800:]}")


def thumbnail(cfg, src, dst, at=1.0, width=360):
    """JPEG-превью кадра."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [cfg["ffmpeg"]["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}",
           "-i", str(src), "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", str(dst)]
    r = subprocess.run(cmd, capture_output=True, creationflags=_NO_WINDOW, timeout=60)
    if r.returncode != 0 or not dst.exists():
        cmd[cmd.index("-ss") + 1] = "0"
        subprocess.run(cmd, capture_output=True, creationflags=_NO_WINDOW, timeout=60)
    return dst.exists()

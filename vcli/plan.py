"""视频计划器：音频 + 图片库 → 可渲染 job.json。

- 分幕：按拍点把音频切成 N 段（`--count`）或每幕固定 `--bars` 小节
- 配图：目录按文件名排序；不足 `--allow-repeat` 时循环；按顺序一一对应
- 自动 pulse：每幕取本幕内的重音（accents）按强度映射成 `pulse.hits`
- `--fx`：额外给每幕加呼吸（breathe）与扩散圆（ripple，重音触发）
- 文件名 → 文字（`--no-auto-text` 关）：`001_1543_星空.jpg` → 年份 1543 + 标题 星空；
  只认 4 位年份（1200–2100），没有年份就把文件名当标题
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import audio_analysis
from .errors import Codes, VcliError

IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".avif"}
_YEAR_RE = re.compile(r"^(?:\d{1,3}[_\-. ]+)?((?:1[2-9]\d{2}|20\d{2}|2100))[_\-. ]*(.*)$")


def gather_images(images) -> list[Path]:
    out: list[Path] = []
    for it in images:
        p = Path(it).expanduser().resolve()
        if p.is_dir():
            out += sorted((q for q in p.iterdir() if q.is_file() and q.suffix.lower() in IMG_EXT),
                          key=lambda q: q.name.lower())
        elif p.is_file():
            out.append(p)
        else:
            raise VcliError(Codes.MISSING_FILE, f"找不到图片: {p}")
    seen: set[Path] = set()
    uniq: list[Path] = []
    for q in out:
        if q not in seen:
            seen.add(q)
            uniq.append(q)
    return uniq


def texts_from_name(path: Path, width: int, height: int) -> list[dict]:
    stem = path.stem
    m = _YEAR_RE.match(stem)
    year = m.group(1) if m else ""
    title = (m.group(2) if m else stem).strip(" _-.")
    title = title or stem
    size = max(28, int(round(height * 0.062)))
    texts: list[dict] = []
    if year:
        texts.append({"content": year, "pos": "top-right", "margin": max(24, int(height * 0.09)),
                      "size": int(round(size * 0.85)), "color": "#DCE6F2", "anim": "char_fade",
                      "start": 0.0, "bold": False, "outline": 1.4})
    texts.append({"content": title, "pos": "bottom-left", "margin": max(24, int(height * 0.11)),
                  "size": size, "color": "#FFFFFF", "anim": "char_fade", "start": 0.0,
                  "outline": 2.2, "max_chars": 22})
    return texts


def plan(audio: str, images, out: str, count: int = 0, bars: float | None = None,
         beats_per_bar: int = 4, duration: float | None = None, fps: int = 30,
         preset: str = "1080p", pulse: bool = True, fx: bool = False,
         auto_text: bool = True, allow_repeat: bool = False, project: str | None = None) -> dict:
    from . import presets
    audio_p = Path(audio).expanduser().resolve()
    if not audio_p.exists():
        raise VcliError(Codes.MISSING_FILE, f"音频不存在: {audio_p}")
    an = audio_analysis.analyze(str(audio_p))
    bpm = float(an["bpm"])
    beat = 60.0 / bpm
    beats = [float(t) for t in an.get("beats") or []]
    dur_total = float(an.get("duration") or 0.0)
    if duration:
        dur_total = min(float(duration), dur_total)
    if dur_total <= 0:
        raise VcliError(Codes.BAD_INPUT, "音频时长无效")

    imgs = gather_images(images)
    if not imgs:
        raise VcliError(Codes.MISSING_FILE, "没有可用图片（支持 jpg/png/webp/bmp/tif）")

    if bars:
        step = float(bars) * int(beats_per_bar) * beat
        durs = []
        t = 0.0
        while t < dur_total - 0.05 and len(durs) < 600:
            d = min(step, dur_total - t)
            if d < step * 0.35 and durs:
                durs[-1] += d            # 尾巴太短并入上一幕
            else:
                durs.append(round(d, 4))
            t += d
    else:
        n = int(count) if count else len(imgs)
        n = max(1, n)
        durs = audio_analysis.scene_durations_from_beats(beats, n, dur_total)
    n_sc = len(durs)
    if n_sc > len(imgs):
        if not allow_repeat:
            raise VcliError(Codes.BAD_INPUT,
                            f"需要 {n_sc} 张图，但只有 {len(imgs)} 张；可用 --count 或 --allow-repeat",
                            hint="--allow-repeat 会循环使用图片")
        imgs = [imgs[i % len(imgs)] for i in range(n_sc)]
    elif len(imgs) > n_sc:
        imgs = imgs[:n_sc]

    # 分辨率（用于文字字号）
    w, h = presets.resolve_size({"preset": preset, "fps": fps}) if preset in presets.PRESETS else (1920, 1080)
    out_path = Path(out).expanduser().resolve()
    base = out_path.parent

    def rel(p: Path) -> str:
        try:
            return os.path.relpath(str(p), str(base)).replace("\\", "/")
        except ValueError:
            return str(p)

    accs = an.get("accents") or []
    smax = max([float(a.get("strength", 1.0)) for a in accs] or [1.0]) or 1.0
    starts = []
    t = 0.0
    for d in durs:
        starts.append(round(t, 4))
        t += d

    cap_amp = 0.04
    scenes = []
    for i, (img, d) in enumerate(zip(imgs, durs)):
        t0, t1 = starts[i], starts[i] + d
        sc: dict = {"type": "image", "src": rel(img), "duration": float(d), "fit": "cover",
                    "kenburns": {"mode": "in" if i % 2 == 0 else "out",
                                 "zoom": 1.06 if pulse else 1.12}}
        if auto_text:
            sc["texts"] = texts_from_name(img, w, h)
        hits = []
        for a in accs:
            at = float(a.get("time", -1.0))
            if t0 <= at < t1:
                k = float(a.get("strength", 1.0)) / smax
                hits.append([round(at - t0, 3), round(cap_amp * (0.25 + 0.75 * k), 4)])
        if pulse and hits:
            sc["pulse"] = {"hits": hits[:48], "cap": cap_amp, "decay": 3.2}
        if fx:
            sc["beat_fx"] = {"breathe": {"amp": 0.008, "period": round(4 * beat, 3)}}
            if hits:
                sc["ripple"] = {"hits": hits[:24], "origins": [[w // 2, h // 2]],
                                "start_radius": 10, "max_radius": int(min(w, h) * 0.32),
                                "life": 1.2, "layers": 2, "layer_gap": 0.15,
                                "opacity": 0.5, "color": "#FFFFFF", "width": 2.5,
                                "glow": 3, "ease": "out"}
        scenes.append(sc)

    project = project or audio_p.stem
    job = {
        "project": project,
        "output": f"out/{project}.mp4",
        "video": {"preset": preset, "fps": fps},
        "audio": {
            "normalize": True, "loudness": -16,
            "bgm": {"src": rel(audio_p), "volume_db": 0, "fade_in": 0.0, "fade_out": 1.0,
                    "loop": False, "ducking": False},
            "analysis": {"bpm": an["bpm"], "duration": an["duration"],
                         "beats": an.get("beats") or [], "accents": an.get("accents") or [],
                         "sections": an.get("sections") or []},
        },
        "scenes": scenes,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "output": str(out_path), "scenes": len(scenes),
            "duration": round(sum(durs), 3), "bpm": bpm, "bars_per_scene": bars,
            "images": len(imgs), "pulse": bool(pulse), "fx": bool(fx)}

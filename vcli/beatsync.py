"""卡点：从音频分析结果计算 `bars` / `snap` 后的场景时长（render 时临时算，或用 `video snap` 写回）。

BPM / 拍点来源（优先级从高到低）：
1. job.audio.analysis        内嵌 {bpm, beats?, accents?, sections?, offset?}
2. job.audio.analysis_path   指向 analyze 输出的 JSON（相对 job 目录）
3. job.audio.bpm + audio.offset
4. 对 job.audio.bgm.src 现场分析（结果缓存在 job 目录 `.vcli-audio-cache.json`）

场景字段：
- `bars`：本幕占 N 小节（可小数）；小节拍数取 `beats_per_bar`（scene → audio → 4）
- `snap`：`"beat" | "accent" | "bar"` 或 `{"start": ..., "end": ...}`；把**幕起点**吸到目标点
- `snap_end`: 同上，吸**幕终点**（等价于 snap.end）
- `snap_window`: 吸附窗口秒（默认 0.12，scene → audio）

吸附通过调整上一幕的 duration 来移动下一幕起点；幕后写回 duration。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import audio_analysis
from .errors import Codes, VcliError


def _base_dir(job: dict) -> Path:
    if job.get("_base"):
        return Path(job["_base"])
    out = job.get("output")
    if out:
        return Path(out).expanduser().resolve().parent
    return Path.cwd()


def _cache_path(job: dict) -> Path:
    return _base_dir(job) / ".vcli-audio-cache.json"


def _file_key(path: str) -> str:
    st = os.stat(path)
    return f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}"


def _extract_times(accents) -> list[float]:
    out = []
    for a in accents or []:
        if isinstance(a, dict) and "time" in a:
            out.append(float(a["time"]))
        elif isinstance(a, (int, float)):
            out.append(float(a))
    return out


def _beat_len(an: dict) -> float:
    beats = an.get("beats") or []
    if an.get("bpm"):
        return 60.0 / float(an["bpm"])
    if len(beats) >= 2:
        return (float(beats[-1]) - float(beats[0])) / max(1, len(beats) - 1)
    return 0.5


def load_analysis(job: dict, recompute: bool = False) -> dict | None:
    """返回 {bpm, beats?, accents?, sections?, offset?}；拿不到返回 None。"""
    a = job.get("audio") or {}
    an = a.get("analysis")
    if isinstance(an, dict) and an.get("bpm"):
        return an
    ap = a.get("analysis_path")
    if ap and Path(ap).exists():
        try:
            data = json.loads(Path(ap).read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict) and data.get("bpm"):
            return data
    bpm = a.get("bpm")
    if bpm:
        offset = float(a.get("offset") or 0.0)
        step = 60.0 / float(bpm)
        beats = [round(offset + k * step, 4) for k in range(4000)]
        return {"bpm": float(bpm), "offset": offset, "beats": beats, "accents": [], "sections": []}

    bgm = a.get("bgm")
    src = bgm.get("src") if isinstance(bgm, dict) else bgm
    if not src:
        return None
    src = str(src)
    if not Path(src).exists():
        raise VcliError(Codes.MISSING_FILE, f"音频不存在，无法自动卡点: {src}")
    cache_file = _cache_path(job)
    key = _file_key(src)
    cache = {}
    if cache_file.exists() and not recompute:
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cache = {}
    if not recompute and isinstance(cache.get(key), dict):
        return cache[key]
    an = audio_analysis.analyze(src)
    cache[key] = an
    try:
        cache_file.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return an


def _snap_targets(an: dict, kind: str, beats_per_bar: int) -> list[float]:
    if kind == "bar":
        beats = an.get("beats") or []
        if beats:
            return [float(t) for t in beats[::max(1, beats_per_bar)]]
        # 没拍点表：按 bpm + offset 算
        bpm = an.get("bpm")
        if bpm:
            step = 60.0 / float(bpm) * beats_per_bar
            off = float(an.get("offset") or 0.0)
            return [off + k * step for k in range(4000)]
        return []
    if kind == "accent":
        return _extract_times(an.get("accents"))
    beats = an.get("beats") or []
    if beats:
        return [float(t) for t in beats]
    bpm = an.get("bpm")
    if bpm:
        step = 60.0 / float(bpm)
        off = float(an.get("offset") or 0.0)
        return [off + k * step for k in range(4000)]
    return []


def _snap_one(value: float, targets: list[float], window: float) -> tuple[float, float | None]:
    best = None
    for t in targets:
        d = t - value
        if abs(d) <= window and (best is None or abs(d) < abs(best)):
            best = d
    if best is None:
        return value, None
    return round(value + best, 4), round(best, 4)


def _snap_spec(scene: dict) -> tuple[str | None, str | None]:
    """返回 (start_kind, end_kind)。"""
    s = scene.get("snap")
    start = end = None
    if isinstance(s, str):
        start = s
    elif isinstance(s, dict):
        start = s.get("start")
        end = s.get("end")
    if scene.get("snap_end") is True:
        end = end or (s if isinstance(s, str) else "beat")
    elif isinstance(scene.get("snap_end"), str):
        end = scene["snap_end"]
    return start, end


def materialize(job: dict, recompute: bool = False) -> dict | None:
    """就地修改 scenes[].duration。没有 bars/snap 时返回 None。"""
    scenes = job.get("scenes") or []
    need = [s for s in scenes if s.get("bars") is not None or s.get("snap")]
    if not need:
        return None
    an = load_analysis(job, recompute=recompute)
    if not an:
        raise VcliError(Codes.BAD_INPUT,
                        "场景使用了 bars/snap，但缺少音频信息",
                        hint="提供 audio.bgm / audio.analysis / audio.analysis_path / audio.bpm+offset 之一")
    a = job.get("audio") or {}
    beat = _beat_len(an)
    default_bpb = int(a.get("beats_per_bar") or 4)
    default_win = float(a.get("snap_window") or 0.12)
    cache_t: dict[tuple[str, int], list[float]] = {}

    def targets(kind: str, bpb: int) -> list[float]:
        k = (kind, bpb)
        if k not in cache_t:
            cache_t[k] = _snap_targets(an, kind, bpb)
        return cache_t[k]

    durations: list[float] = []
    starts: list[float] = []
    notes: list[dict] = []
    prev_dur = 0.0
    prev_start = 0.0
    for i, sc in enumerate(scenes):
        tr = float((sc.get("transition") or {}).get("duration") or 0.0) if i > 0 else 0.0
        start = (prev_start + prev_dur - tr) if i > 0 else 0.0
        bpb = int(sc.get("beats_per_bar") or default_bpb)
        win = float(sc.get("snap_window") or default_win)
        s_kind, e_kind = _snap_spec(sc)

        if i > 0 and s_kind:
            tgt = targets(s_kind, bpb)
            snapped, delta = _snap_one(start, tgt, win)
            if delta is not None and durations:
                durations[i - 1] = max(0.2, durations[i - 1] + delta)
                start = snapped
                notes.append({"index": i, "what": "start", "kind": s_kind, "delta": delta})

        if sc.get("bars") is not None:
            dur = float(sc["bars"]) * bpb * beat
        else:
            dur = float(sc.get("duration") or 0.0)
        if e_kind:
            tgt = targets(e_kind, bpb)
            snapped, delta = _snap_one(start + dur, tgt, win)
            if delta is not None:
                dur = snapped - start
                notes.append({"index": i, "what": "end", "kind": e_kind, "delta": delta})
        dur = max(0.2, dur)
        durations.append(round(dur, 4))
        starts.append(round(start, 4))
        prev_dur, prev_start = durations[-1], starts[-1]

    for sc, d in zip(scenes, durations):
        sc["duration"] = d
    return {"source": "analysis" if an.get("beats") else "bpm",
            "bpm": an.get("bpm"), "beat": round(beat, 4),
            "durations": durations, "starts": starts, "notes": notes}


def write_back(job_path: str | Path, out_path: str | Path | None = None,
               recompute: bool = False) -> dict:
    """读取原始 job.json → materialize → 只把 duration 写回（保留其它字段与格式风格）。"""
    from . import spec

    job, jp = spec.load_job(job_path)
    info = materialize(job, recompute=recompute)
    if not info:
        return {"ok": True, "changed": False, "job": str(jp)}
    raw = json.loads(Path(job_path).read_text(encoding="utf-8-sig"))
    for i, sc in enumerate(raw.get("scenes") or []):
        if i < len(info["durations"]):
            sc["duration"] = info["durations"][i]
    dest = Path(out_path).expanduser().resolve() if out_path else jp
    dest.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    info = {**info, "ok": True, "changed": True, "job": str(dest)}
    return info

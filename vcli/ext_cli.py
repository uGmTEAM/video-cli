"""把 vcli.extensions 里的可选扩展接到命令行（懒加载，重依赖不拖慢启动）。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .errors import Codes, VcliError


def _require(tool: str) -> None:
    if not shutil.which(tool):
        raise VcliError(Codes.DEP_MISSING, f"缺少系统依赖: {tool}",
                        hint="容器内自带；本机请先安装 ffmpeg（含 ffprobe）")


def beat(path: str, scenes: int = 0, threshold_db: float = -35.0) -> dict:
    """音频节拍检测：BPM / 起音点，可选给 N 幕的建议时长。"""
    from .extensions import audio_beatmatch as ab

    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise VcliError(Codes.MISSING_FILE, f"音频不存在: {p}")
    _require("ffmpeg")
    _require("ffprobe")
    beats = ab.detect_beats(str(p), threshold_rms_db=threshold_db)
    bpm = ab.detect_bpm(str(p))
    dur = ab.audio_duration(str(p))
    res = {"ok": True, "path": str(p), "duration": round(float(dur), 3),
           "bpm": round(float(bpm), 2), "beat_count": len(beats),
           "beats": [round(float(x), 3) for x in beats]}
    if scenes and scenes > 0:
        durs = ab.scene_pacing(str(p), int(scenes))
        res["scene_count"] = len(durs)
        res["scene_durations"] = [round(float(d), 3) for d in durs]
    return res


def select(dirs, count: int = 5, duration: float | None = None,
           aspect: str | None = None, out: str | None = None) -> dict:
    """从目录自动挑选素材，生成 job.scenes 数组。"""
    from .extensions import scene_selector as ss

    _require("ffprobe")
    scenes = ss.generate_scenes(dirs, count=int(count), total_duration=duration, aspect=aspect)
    res = {"ok": True, "count": len(scenes), "scenes": scenes}
    if out:
        op = Path(out).expanduser().resolve()
        op.parent.mkdir(parents=True, exist_ok=True)
        op.write_text(json.dumps(scenes, ensure_ascii=False, indent=2), encoding="utf-8")
        res["output"] = str(op)
    return res


def autocrop(path: str, width: int = 1080, height: int = 1920) -> dict:
    """主体检测 + autocrop 滤镜串（需要 ultralytics / opencv）。"""
    from .extensions import autocrop as ac

    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise VcliError(Codes.MISSING_FILE, f"素材不存在: {p}")
    if not ac.is_available():
        raise VcliError(Codes.DEP_MISSING, "autocrop 需要 ultralytics 与 opencv-python-headless",
                        hint="pip install ultralytics opencv-python-headless")
    boxes = ac.detect(str(p))
    filt = ac.autocrop_video_filter(str(p), width, height)
    return {"ok": True, "path": str(p), "width": width, "height": height,
            "boxes": [getattr(b, "__dict__", b) for b in boxes], "filter": filt}


def status() -> dict:
    """列出 10 个扩展模块及其可用状态。"""
    from .extensions import (audio_beatmatch, autocrop, chromium_subs,  # noqa: F401
                             ffmpeg_filter_builder, runtime, scene_selector,
                             spatial_math, speech_ai, temporal_math, wordtiming)

    mods = {
        "audio_beatmatch": {"kind": "pure", "ready": True,
                            "desc": "BGM 节拍/起音检测 + 场景时长对齐（video beat）"},
        "scene_selector": {"kind": "pure", "ready": True,
                           "desc": "目录自动选素材生成 scenes（video select）"},
        "ffmpeg_filter_builder": {"kind": "pure", "ready": True,
                                  "desc": "filter_complex 字符串构造（库）"},
        "spatial_math": {"kind": "pure", "ready": True,
                         "desc": "cover/contain/crop 几何计算（库）"},
        "temporal_math": {"kind": "pure", "ready": True,
                          "desc": "帧/秒互转与时间线运算（库）"},
        "wordtiming": {"kind": "pure", "ready": True,
                       "desc": "词级时间戳运算（库）"},
        "autocrop": {"kind": "ai", "ready": autocrop.is_available(),
                     "desc": "YOLOv8 主体检测（video autocrop）"},
        "speech_ai": {"kind": "ai", "ready": speech_ai.is_available(),
                      "desc": "WhisperX 转写（库）"},
        "chromium_subs": {"kind": "ai", "ready": chromium_subs.is_available(),
                          "desc": "Chromium 动画字幕（库）"},
        "runtime": {"kind": "infra", "ready": True, "desc": "AI 运行时自动安装"},
    }
    return {"ok": True, "count": len(mods), "extensions": mods}

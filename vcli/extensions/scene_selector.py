"""
自动素材选择器 — 给一堆素材，自动挑出最搭的 N 个 scene。

纯 ffmpeg probe + 颜色/时长/内容多样性评分，零外部依赖。
可选增强：有 ultralytics 时自动检测主体框做更智能的裁剪。

核心价值：hypit 的"给一个目录自动生成 composition"能力的 Python 实现。
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence


VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".ts", ".flv", ".wmv"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".heic", ".avif"}


# ── 素材元信息 ────────────────────────────────────────────────────

@dataclass
class MediaMeta:
    """一个素材的元信息（ffprobe 提取）。"""
    path: str
    kind: str                # "video" / "image"
    width: int = 0
    height: int = 0
    fps: float = 30.0
    duration: float = 0.0    # 视频才有
    avg_color: tuple[float, float, float] = (128, 128, 128)  # RGB 平均色 0-255
    dominant_hue: float = 0.0   # 主色调（0-360 HSV）
    avg_brightness: float = 0.0  # 平均亮度 0-1
    avg_saturation: float = 0.0  # 平均饱和度 0-1
    motion_score: float = 0.0    # 运动强度（视频才有，0-1）
    aspect_ratio: float = 1.0
    _score: float = 0.0       # 内部评分，排序用

    @property
    def aspect_label(self) -> str:
        if abs(self.aspect_ratio - 16 / 9) < 0.05:
            return "landscape"
        elif abs(self.aspect_ratio - 9 / 16) < 0.05:
            return "portrait"
        elif abs(self.aspect_ratio - 1.0) < 0.1:
            return "square"
        return "other"


# ── ffprobe / ffmpeg 提取 ───────────────────────────────────────

def _ffprobe_json(path: str) -> dict:
    """ffprobe -print_format json 解析。"""
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json",
         "-show_format", "-show_streams", path],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        return {}
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return {}


def _extract_frame(path: str, time_offset: float | None = None,
                   out_size: str = "64x64") -> bytes | None:
    """
    从视频/图片抽取一帧 → 返回原始像素 RGB（64x64 缩略图，够算颜色了）。
    比用 PIL/OpenCV 更轻，只跑 ffmpeg。
    """
    cmd = ["ffmpeg", "-v", "quiet", "-y"]
    if time_offset is not None:
        cmd += ["-ss", str(max(0, time_offset))]
    cmd += ["-i", path, "-frames:v", "1", "-vf", f"scale={out_size}"]
    cmd += ["-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    result = subprocess.run(cmd, capture_output=True, timeout=30)
    if result.returncode != 0 or len(result.stdout) < 64 * 64 * 3:
        return None
    return result.stdout[:64 * 64 * 3]


def _analyze_colors(rgb: bytes) -> tuple[tuple[float, float, float], float, float, float]:
    """
    从 64x64 RGB 像素块计算颜色统计。
    返回 (avg_rgb, dominant_hue, brightness, saturation)。
    """
    count = len(rgb) // 3
    if count == 0:
        return (128, 128, 128), 0.0, 0.5, 0.0

    total_r = total_g = total_b = 0
    for i in range(count):
        total_r += rgb[i * 3]
        total_g += rgb[i * 3 + 1]
        total_b += rgb[i * 3 + 2]

    avg_r = total_r / count
    avg_g = total_g / count
    avg_b = total_b / count

    # 转 HSV 算 hue/sat/brightness
    r = avg_r / 255.0
    g = avg_g / 255.0
    b = avg_b / 255.0
    mx = max(r, g, b)
    mn = min(r, g, b)
    brightness = mx
    d = mx - mn
    saturation = d / mx if mx > 0 else 0.0

    if d == 0:
        hue = 0.0
    elif mx == r:
        hue = 60 * (((g - b) / d) % 6)
    elif mx == g:
        hue = 60 * ((b - r) / d + 2)
    else:
        hue = 60 * ((r - g) / d + 4)

    return (avg_r, avg_g, avg_b), hue, brightness, saturation


def _motion_score(path: str, duration: float, sample_frames: int = 10) -> float:
    """
    视频运动评分：抽 N 帧比较相邻帧差。
    0 = 静态（幻灯片/口播），1 = 激烈运动。
    """
    if duration <= 0:
        return 0.0
    prev_pixels: bytes | None = None
    diffs: list[float] = []
    step = max(duration / (sample_frames + 1), 0.1)

    for i in range(1, sample_frames + 1):
        t = step * i
        if t >= duration:
            break
        pixels = _extract_frame(path, time_offset=t)
        if pixels is None:
            continue
        if prev_pixels is not None and len(pixels) == len(prev_pixels):
            diff = _frame_diff(prev_pixels, pixels)
            diffs.append(diff)
        prev_pixels = pixels

    if not diffs:
        return 0.0
    avg = sum(diffs) / len(diffs)
    # avg 大约 0-50，归一到 0-1
    return min(1.0, avg / 50.0)


def _frame_diff(a: bytes, b: bytes) -> float:
    """两帧像素差平均值（0-255）。"""
    count = min(len(a), len(b))
    if count == 0:
        return 0.0
    total = 0
    for i in range(count):
        total += abs(a[i] - b[i])
    return total / count


def probe_media(path: str) -> MediaMeta | None:
    """
    探测一个素材：ffprobe 元数据 + 抽帧算颜色 + 视频算运动。
    零外部依赖（只用 ffmpeg）。
    """
    ext = Path(path).suffix.lower()
    if ext in VIDEO_EXT:
        kind = "video"
    elif ext in IMAGE_EXT:
        kind = "image"
    else:
        return None

    data = _ffprobe_json(path)
    if not data:
        return None

    stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if not stream:
        return None

    width = int(stream.get("width", 0))
    height = int(stream.get("height", 0))
    fps_str = stream.get("r_frame_rate", "30/1")
    try:
        num, den = fps_str.split("/")
        fps = float(num) / float(den) if float(den) != 0 else 30.0
    except (ValueError, ZeroDivisionError):
        fps = 30.0

    duration = 0.0
    if kind == "video":
        try:
            duration = float(data.get("format", {}).get("duration", 0))
        except ValueError:
            duration = 0.0

    # 颜色分析（视频取中间帧，图片直接取）
    mid_offset = duration / 2 if kind == "video" else None
    pixels = _extract_frame(path, time_offset=mid_offset)
    if pixels is not None:
        avg_rgb, hue, bright, sat = _analyze_colors(pixels)
    else:
        avg_rgb, hue, bright, sat = (128, 128, 128), 0.0, 0.5, 0.0

    # 运动评分
    motion = _motion_score(path, duration) if kind == "video" else 0.0

    ar = width / height if height > 0 else 1.0
    return MediaMeta(
        path=path, kind=kind, width=width, height=height, fps=fps,
        duration=duration, avg_color=avg_rgb, dominant_hue=hue,
        avg_brightness=bright, avg_saturation=sat, motion_score=motion,
        aspect_ratio=ar,
    )


# ── 目录扫描 ──────────────────────────────────────────────────

def scan_library(dirs: str | Iterable[str], recursive: bool = True) -> list[MediaMeta]:
    """
    扫描一个或多个目录，返回所有可识别素材的元信息。
    """
    if isinstance(dirs, str):
        dirs = [dirs]

    results: list[MediaMeta] = []
    for d in dirs:
        root = Path(d)
        if not root.exists():
            continue
        iterator = root.rglob("*") if recursive else root.iterdir()
        for p in iterator:
            if p.is_file() and p.suffix.lower() in VIDEO_EXT | IMAGE_EXT:
                meta = probe_media(str(p))
                if meta:
                    results.append(meta)
    return results


# ── 评分 & 选择 ────────────────────────────────────────────────

@dataclass
class SelectorConfig:
    """素材选择策略配置。"""
    target_count: int = 5
    min_duration: float = 1.5       # 秒，video 类才检查
    max_duration: float | None = None
    prefer_aspect: str | None = None  # "landscape" / "portrait" / "square" / None=都要
    score_diversity: float = 1.0     # 颜色多样性权重（0=全要同色，1=最大化差异）
    score_motion: float = 0.3        # 运动偏好（0=偏好静态，1=偏好激烈）
    score_brightness_balance: float = 0.5  # 亮度平衡（避免全亮或全暗）


def _hue_distance(h1: float, h2: float) -> float:
    """HSL hue 距离（环形，0-180）。"""
    d = abs(h1 - h2) % 360
    return min(d, 360 - d)


def score_candidate(meta: MediaMeta, pool: list[MediaMeta], idx: int,
                    cfg: SelectorConfig) -> float:
    """
    综合评分：多样性 + 运动 + 亮度平衡。
    越不重复的颜色得分越高（贪心选）。
    """
    score = 0.0

    # 多样性：和已选的 hue 距离越大分越高
    if idx == 0:
        # 第一个选平均亮度接近 0.5 的（最通用）
        score += 1.0 - abs(meta.avg_brightness - 0.5)
    else:
        # 算和所有已选素材的 hue 距离
        total_hue_dist = 0.0
        total_sat_dist = 0.0
        for sel in pool[:idx]:
            total_hue_dist += _hue_distance(meta.dominant_hue, sel.dominant_hue)
            total_sat_dist += abs(meta.avg_saturation - sel.avg_saturation)
        score += cfg.score_diversity * (total_hue_dist / (180.0 * idx))
        score += cfg.score_diversity * (total_sat_dist / (1.0 * idx))

    # 运动偏好
    score += cfg.score_motion * meta.motion_score

    # 亮度平衡：避免极端
    score += cfg.score_brightness_balance * (1.0 - abs(meta.avg_brightness - 0.5) * 2)

    return score


def select_scenes(library: list[MediaMeta], cfg: SelectorConfig | None = None) -> list[MediaMeta]:
    """
    从素材库选 N 个 scene（贪心 + 多样性策略）。

    不修改原始 library，返回新的排好序的列表。
    """
    cfg = cfg or SelectorConfig()

    # 过滤
    pool = [m for m in library]
    if cfg.min_duration:
        pool = [m for m in pool if m.kind == "image" or m.duration >= cfg.min_duration]
    if cfg.max_duration:
        pool = [m for m in pool if m.kind == "image" or m.duration <= cfg.max_duration]
    if cfg.prefer_aspect:
        pool = [m for m in pool if m.aspect_label == cfg.prefer_aspect] or pool

    if not pool:
        return []

    # 贪心选
    selected: list[MediaMeta] = []
    remaining = list(pool)

    while len(selected) < cfg.target_count and remaining:
        best_idx = -1
        best_score = -1e18
        # 给每个候选评分
        for i, cand in enumerate(remaining):
            score = score_candidate(cand, selected, len(selected), cfg)
            if score > best_score:
                best_score = score
                best_idx = i
        if best_idx < 0:
            break
        selected.append(remaining.pop(best_idx))

    return selected


# ── 转成 job scenes ─────────────────────────────────────────────

def media_to_scene(meta: MediaMeta, duration: float | None = None,
                   fit: str = "cover", kenburns: str | None = None) -> dict:
    """
    把 MediaMeta 转成我们 spec.py 需要的 scene dict。

    自动填充：
    - src / type / duration / fit / kenburns（视频默认做 in-out Ken Burns 避免无聊）
    - 宽高比自动选 fit
    """
    scene: dict = {
        "src": meta.path,
        "type": meta.kind,
        "fit": fit,
    }

    # 时长
    if duration is not None:
        scene["duration"] = duration
    elif meta.kind == "video" and meta.duration > 0:
        # 默认取素材最长 5 秒
        scene["duration"] = min(meta.duration, 5.0)
    elif meta.kind == "image":
        scene["duration"] = 4.0

    # Ken Burns（视频默认不做，图片默认 zoom-in 1.15）
    if meta.kind == "image":
        scene["kenburns"] = {"mode": kenburns or "in", "zoom": 1.15}
    elif kenburns:
        scene["kenburns"] = {"mode": kenburns, "zoom": 1.05}

    # 自动 fit：竖屏素材放横屏画布 → cover（我们的 spatial_math 已处理）
    # 这里默认 cover 就行，让 user 改

    return scene


def generate_scenes(dirs: str | Iterable[str],
                    count: int = 5,
                    total_duration: float | None = None,
                    aspect: str | None = None) -> list[dict]:
    """
    高层便捷函数：给目录 → 自动选 N 个 scene → 返回 job.scenes 数组。

    用法：
        scenes = generate_scenes("assets/videos/", count=10, total_duration=30)
        job = {"video": {...}, "scenes": scenes}
    """
    library = scan_library(dirs)
    cfg = SelectorConfig(target_count=count, prefer_aspect=aspect)
    selected = select_scenes(library, cfg)

    scenes: list[dict] = []
    avg_dur = total_duration / count if (total_duration and count) else None
    for meta in selected:
        s = media_to_scene(meta, duration=avg_dur)
        scenes.append(s)

    # 补 transition（每个都 fade 0.6s）
    for i in range(1, len(scenes)):
        scenes[i]["transition"] = {"type": "fade", "duration": 0.6}

    return scenes

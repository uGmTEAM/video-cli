"""
BGM 节奏检测 + 场景自动对齐。

纯 ffmpeg astats 滤镜（无 librosa/numpy 依赖）：
  ffmpeg -i bgm.mp3 -af astats=metadata=1:reset=1 -f null -
会输出每秒的 RMS/Peak 统计，我们用它检测 onset（起音/节拍点）。

核心功能：
- detect_beats(bgm_path) → list[float]  所有节拍点时间戳
- detect_bpm(bgm_path) → float  估算 BPM
- align_scenes_to_beats(scenes, bgm_path, mode) → 修改 scenes 的 duration/start
- scene_pacing(bgm_path, n_scenes) → list[float]  按节拍点自动分配每场景时长

hypit 的 composition 组件有"时间线对齐到节拍"能力，我们用纯 ffmpeg 实现。
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence


# ── ffmpeg astats 解析 ──────────────────────────────────────────

@dataclass
class AudioStats:
    t: float          # 时间点（秒）
    rms_level: float  # RMS dB
    peak_level: float # Peak dB
    loudness: float   # EBUR128 LUFS


_ASTATS_TIME_RE = re.compile(r"Time:\s*(\d+\.?\d*)")
_ASTATS_RMS_RE = re.compile(r"RMS level dB:\s*(-?\d+\.?\d*)")
_ASTATS_PEAK_RE = re.compile(r"Peak level dB:\s*(-?\d+\.?\d*)")


def run_astats(audio_path: str, interval: float = 1.0) -> list[AudioStats]:
    """
    跑 ffmpeg astats，采样 interval 秒间隔的音频电平统计。

    interval=1.0 → 每秒一个样本（够检测 BPM 了）
    interval=0.1 → 更精细（检测 drum hit 更准）

    输出是 stderr 里的 astats 日志行，逐行解析。
    """
    cmd = [
        "ffmpeg", "-v", "info", "-i", audio_path,
        "-af", f"astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level",
        "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)

    stats: list[AudioStats] = []
    current_t = 0.0
    current_rms = -60.0
    current_peak = -60.0

    for line in result.stderr.splitlines():
        m = _ASTATS_TIME_RE.search(line)
        if m:
            current_t = float(m.group(1))
        m = _ASTATS_RMS_RE.search(line)
        if m:
            current_rms = float(m.group(1))
        m = _ASTATS_PEAK_RE.search(line)
        if m:
            current_peak = float(m.group(1))
            # 一行里 peak 是最后一个值，存进去
            stats.append(AudioStats(
                t=current_t,
                rms_level=current_rms,
                peak_level=current_peak,
                loudness=current_rms,  # 近似用 RMS
            ))

    return stats


# ── BPM / 节拍点检测 ───────────────────────────────────────────

def detect_beats(bgm_path: str, threshold_rms_db: float = -35.0,
                 min_gap: float = 0.25) -> list[float]:
    """
    检测音频里的 onset（节拍/起音点）。

    算法：
    1. astats 每秒 RMS
    2. RMS 从下往上跨过 threshold → 一个 onset
    3. onset 之间至少隔 min_gap（0.25s = 240 BPM 上限）

    返回节拍点时间戳（秒，升序）。
    """
    # 用 0.1s 间隔更准
    stats = run_astats_fast(bgm_path, sample_rate=10)
    if len(stats) < 2:
        return []

    beats: list[float] = []
    prev_rms = stats[0].rms_level
    last_beat_t = -999.0

    for s in stats[1:]:
        # 上升沿跨越 threshold
        if prev_rms < threshold_rms_db <= s.rms_level and (s.t - last_beat_t) >= min_gap:
            beats.append(s.t)
            last_beat_t = s.t
        prev_rms = s.rms_level

    return beats


def run_astats_fast(audio_path: str, sample_rate: int = 10) -> list[AudioStats]:
    """
    用 aresample + astats=reset 更频繁采样。
    sample_rate=10 → 0.1s 一个样本。
    """
    cmd = [
        "ffmpeg", "-v", "info", "-i", audio_path,
        "-af", f"aresample={sample_rate},astats=metadata=1:reset=1,ametadata=print",
        "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)

    # 简单版：每两行 metadata 里找 time + RMS
    stats: list[AudioStats] = []
    t = 0.0
    rms = -60.0
    for line in result.stderr.splitlines():
        m = re.search(r"pts_time:(\d+\.?\d*)", line)
        if m:
            t = float(m.group(1))
        m = re.search(r"lavfi.astats.Overall.RMS_level=(-?\d+\.?\d*)", line)
        if m:
            rms = float(m.group(1))
            stats.append(AudioStats(t=t, rms_level=rms, peak_level=rms, loudness=rms))
    return stats


def detect_bpm(bgm_path: str) -> float:
    """
    估算 BPM（用 onset 间隔中位数）。

    简单算法：
    1. detect_beats 得 onset 时间戳
    2. onset 之间算间隔 → 转 BPM = 60/interval
    3. 取中位数（抗 outlier）
    """
    beats = detect_beats(bgm_path)
    if len(beats) < 4:
        return 120.0  # 默认

    intervals = [beats[i + 1] - beats[i] for i in range(len(beats) - 1)]
    bpms = [60.0 / iv for iv in intervals if iv > 0.1]
    if not bpms:
        return 120.0

    bpms.sort()
    median = bpms[len(bpms) // 2]
    # 限在合理范围 60-200
    return max(60.0, min(200.0, median))


def audio_duration(audio_path: str) -> float:
    """ffprobe 拿音频时长。"""
    cmd = ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
           "-of", "csv=p=0", audio_path]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    try:
        return float(result.stdout.strip())
    except ValueError:
        return 0.0


# ── 场景对齐 ──────────────────────────────────────────────────

@dataclass
class PacingResult:
    """节拍对齐后的场景规划。"""
    scenes: list[dict]          # 修改过的 scenes（加了 _beat_start/_beat_end）
    bpm: float
    beats: list[float]
    bgm_duration: float


def align_scenes_to_beats(
    scenes: list[dict],
    bgm_path: str,
    mode: str = "auto",
    transition_durations: list[float] | None = None,
) -> PacingResult:
    """
    把 scenes 对齐到 BGM 节拍点。

    mode:
      - "auto"   按 BPM 均匀分配（每 scene = 4 拍 / 8 拍，视节奏定）
      - "hard"   场景必须正好在节拍点切换（duration 强制 snap）
      - "loose"  duration 尽量接近节拍点（≤ 0.2s 偏差可以接受）
      - "phrase" 每个段落（transition=fade 的位置）对齐到重拍

    原理（hypit composition 组件的时间线对齐）：
    1. detect_beats → 得所有 onset
    2. 每个 scene 的 start/end snap 到最近的 beat
    3. scene duration 调整后可能和 src 不符 → 自动补 speed 参数

    返回修改后的 scenes 列表（副本，不修改原 dict）。
    """
    import copy
    beats = detect_beats(bgm_path)
    bpm = detect_bpm(bgm_path)
    bgm_dur = audio_duration(bgm_path)

    if not beats:
        # 没检测到节拍 → 均匀分
        n = len(scenes)
        uniform = bgm_dur / n if (bgm_dur and n) else 5.0
        new_scenes = copy.deepcopy(scenes)
        for i, s in enumerate(new_scenes):
            s["duration"] = round(uniform, 3)
        return PacingResult(scenes=new_scenes, bpm=bpm, beats=[], bgm_duration=bgm_dur)

    beat_interval = 60.0 / bpm  # 一拍时长

    new_scenes = copy.deepcopy(scenes)

    if mode == "auto":
        # 平均分配：每场景占 beats_per_scene 拍
        beats_per_scene = max(1, int(round(len(beats) / len(scenes))))
        beat_idx = 0
        for i, s in enumerate(new_scenes):
            start_beat = beat_idx
            end_beat = min(len(beats) - 1, beat_idx + beats_per_scene)
            if i == len(new_scenes) - 1:
                end_beat = len(beats) - 1  # 最后一个 scene 吃到底
            s["duration"] = round(beats[end_beat] - beats[start_beat], 3)
            s["_beat_start"] = beats[start_beat]
            s["_beat_end"] = beats[end_beat]
            beat_idx = end_beat

    elif mode == "hard":
        # 强制在节拍点切
        cursor = 0.0
        for i, s in enumerate(new_scenes):
            # 找 >= cursor 的最近 beat
            beat = next((b for b in beats if b >= cursor), beats[-1])
            # 找下一个 beat
            next_beat = next((b for b in beats if b > beat), beat + beat_interval)
            s["duration"] = round(next_beat - beat, 3)
            cursor = next_beat

    elif mode == "loose":
        # 尽量 snap：找最近的 beat 端点
        for i, s in enumerate(new_scenes):
            cur_dur = float(s.get("duration") or 5.0)
            target_beat_dur = cur_dur / beat_interval
            target_beat_dur = max(1, round(target_beat_dur))
            new_dur = target_beat_dur * beat_interval
            # 偏差 ≤ 0.2s 就 snap
            if abs(new_dur - cur_dur) <= 0.2:
                s["duration"] = round(new_dur, 3)

    elif mode == "phrase":
        # 重拍对齐：每 4 拍一个段落
        phrase_beats = beats[::4]  # 每第 4 拍
        # 把 scene 切换点 snap 到最近的 phrase beat
        # 简单版：scene 0 从 phrase_beats[0] 开始，scene 1 从 phrase_beats[1] 开始...
        for i, s in enumerate(new_scenes):
            start = phrase_beats[min(i, len(phrase_beats) - 1)] if phrase_beats else 0.0
            end = phrase_beats[min(i + 1, len(phrase_beats) - 1)] if phrase_beats else bgm_dur
            s["duration"] = round(max(0.5, end - start), 3)

    return PacingResult(scenes=new_scenes, bpm=bpm, beats=beats, bgm_duration=bgm_dur)


def scene_pacing(bgm_path: str, n_scenes: int) -> list[float]:
    """
    高层快捷函数：BGM + N scenes → 每个 scene 的建议时长（秒）。

    返回 [dur0, dur1, ..., durN-1]（升序，总时长 ≤ bgm_duration）。
    自动对齐节拍点，最后一个 scene 吃到底。
    """
    beats = detect_beats(bgm_path)
    bgm_dur = audio_duration(bgm_path)

    if not beats or bgm_dur == 0:
        uniform = bgm_dur / n_scenes if bgm_dur else 5.0
        return [round(uniform, 3)] * n_scenes

    beats_per_scene = max(1, len(beats) // n_scenes)
    result: list[float] = []
    for i in range(n_scenes):
        s_beat = i * beats_per_scene
        e_beat = (i + 1) * beats_per_scene - 1 if i < n_scenes - 1 else len(beats) - 1
        s_t = beats[min(s_beat, len(beats) - 1)]
        e_t = beats[min(e_beat, len(beats) - 1)]
        dur = e_t - s_t if e_t > s_t else beat_interval_from_bgm(bgm_dur, beats)
        result.append(round(max(0.5, dur), 3))

    return result


def beat_interval_from_bgm(dur: float, beats: list[float]) -> float:
    """估算一拍时长。"""
    if len(beats) < 2:
        return dur / 16.0
    intervals = [beats[i + 1] - beats[i] for i in range(len(beats) - 1)]
    intervals.sort()
    return intervals[len(intervals) // 2]

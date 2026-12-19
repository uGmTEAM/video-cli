"""音频分析（纯标准库 + ffmpeg，零 numpy 依赖）。

- extract_audio：从视频/音频抽音轨 → wav/mp3/m4a
- analyze：解码成单声道 11025Hz → 10ms 帧能量起音曲线 → 自相关定速 → DP 跟拍（Ellis 风格）
  → 重音提取（分位阈值 + 最小间隔）→ 段落边界（电平跳变）

DP 跟拍公式：score(i) = onset(i) + max_τ [ score(i-τ) - λ·(ln(τ/P))² ]，τ∈[P/2, 2P]
"""
from __future__ import annotations

import math
import subprocess
from array import array
from pathlib import Path

from . import util
from .errors import Codes, VcliError

SR = 11025          # 分析用采样率
HOP = 110           # 10ms 帧移
WIN = 330           # 30ms 帧长


# ---------------------------------------------------------------- 抽音轨
def extract_audio(src: str, out: str | None = None, sample_rate: int = 44100,
                  channels: int = 2) -> dict:
    """用 ffmpeg 从视频/音频抽音轨输出 wav/mp3/m4a。"""
    sp = Path(src).expanduser().resolve()
    if not sp.exists():
        raise VcliError(Codes.MISSING_FILE, f"素材不存在: {sp}")
    if out is None:
        op = sp.with_suffix(".wav")
    else:
        op = Path(out).expanduser().resolve()
        if op.suffix == "" or op.is_dir():
            op = op / (sp.stem + ".wav")
    util.ensure_parent(op)
    cmd = [util.ffmpeg_bin(), "-y", "-v", "error", "-i", str(sp), "-vn",
           "-ac", str(int(channels)), "-ar", str(int(sample_rate))]
    suf = op.suffix.lower()
    if suf == ".mp3":
        cmd += ["-c:a", "libmp3lame", "-q:a", "2"]
    elif suf in (".m4a", ".aac"):
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    elif suf == ".wav":
        cmd += ["-c:a", "pcm_s16le"]
    else:
        cmd += ["-c:a", "pcm_s16le"]
    cmd += [str(op)]
    util.run_cmd(cmd, timeout=600, what="ffmpeg 抽音轨")
    info = util.probe(op)
    return {"ok": True, "output": str(op), "duration": info.get("duration"),
            "sample_rate": int(sample_rate), "channels": int(channels)}


# ---------------------------------------------------------------- 解码
def decode_mono(path: str, sr: int = SR) -> array:
    """ffmpeg 解码成单声道 16bit PCM（内存数组）。"""
    cmd = [util.ffmpeg_bin(), "-v", "error", "-i", str(path), "-vn", "-ac", "1",
           "-ar", str(sr), "-f", "s16le", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=600)
    except subprocess.TimeoutExpired:
        raise VcliError(Codes.FFMPEG_FAILED, "解码音频超时")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace")[-400:]
        raise VcliError(Codes.FFMPEG_FAILED, "解码音频失败", details=err)
    a = array("h")
    a.frombytes(proc.stdout[: len(proc.stdout) // 2 * 2])
    return a


# ---------------------------------------------------------------- 起音曲线
def energy_frames(samples, win: int = WIN, hop: int = HOP) -> list[float]:
    """滑动帧能量（int16 平方均值），O(n)。"""
    n = len(samples)
    if n < win:
        return []
    win_sum = 0.0
    for j in range(win):
        v = samples[j]
        win_sum += v * v
    out = [win_sum / win]
    k = hop
    while k + win <= n:
        for j in range(k - hop, k):
            v = samples[j]
            win_sum -= v * v
        for j in range(k + win - hop, k + win):
            v = samples[j]
            win_sum += v * v
        out.append(win_sum / win)
        k += hop
    return out


def onset_strength(energy: list[float], fps: float, base_s: float = 0.5) -> list[float]:
    """能量对数的正差分，去掉 0.5s 局部均值基线后归一化到 [0,1]。"""
    logE = [math.log10(e + 1.0) for e in energy]
    n = len(logE)
    if n == 0:
        return []
    bw = max(1, int(fps * base_s))
    raw = [0.0] * n
    for i in range(1, n):
        d = logE[i] - logE[i - 1]
        if d > 0:
            raw[i] = d
    pref = [0.0] * (n + 1)
    for i, v in enumerate(raw):
        pref[i + 1] = pref[i] + v
    onset = [0.0] * n
    for i in range(n):
        lo = max(0, i - bw + 1)
        loc = (pref[i + 1] - pref[lo]) / (i - lo + 1)
        v = raw[i] - loc * 0.6          # 去掉局部基线（部分）
        if v > 0:
            onset[i] = v
    mx = max(onset) or 1.0
    return [v / mx for v in onset]


# ---------------------------------------------------------------- 定速
def autocorr_tempo(onset: list[float], fps: float,
                   bpm_min: float = 60.0, bpm_max: float = 190.0) -> float:
    """自相关定速：对半拍/倍拍做谐波偏好（优先 90–160），返回 BPM。"""
    n = len(onset)
    if n < 200:
        return 120.0
    # 全分辨率（10ms）自相关：20ms 降采样下 lag 量化会让 128 BPM 被读成 125/130
    x = onset
    m = len(x)
    mean = sum(x) / m
    x = [v - mean for v in x]
    # 前缀平方和，避免长 lag 天然占优
    pref = [0.0] * (m + 1)
    for i, v in enumerate(x):
        pref[i + 1] = pref[i] + v * v

    lag_min = max(2, int(60.0 / bpm_max * fps))
    lag_max = min(m - 2, int(60.0 / bpm_min * fps))

    def corr(lag: int) -> float:
        s = 0.0
        end = m - lag
        for i in range(0, end):
            s += x[i] * x[i + lag]
        den = math.sqrt(max(1e-12, pref[end] * (pref[m] - pref[lag])))
        return s / den

    scored = []
    raw = {}
    for lag in range(lag_min, lag_max + 1):
        c = corr(lag)
        raw[lag] = c
        c2 = corr(lag * 2) if lag * 2 <= lag_max else 0.0
        bpm = 60.0 * fps / lag
        prior = 1.25 if 90.0 <= bpm <= 160.0 else (0.85 if bpm < 80.0 else 1.0)
        scored.append(((c + 0.35 * c2) * prior, bpm, lag))
    scored.sort(reverse=True)
    top_score, bpm, best_lag = scored[0]

    # 抛物线插值细化 lag（峰在相邻三点间）
    c0, c1, c2 = raw.get(best_lag - 1), raw[best_lag], raw.get(best_lag + 1)
    if c0 is not None and c2 is not None and (c0 - 2 * c1 + c2) != 0:
        delta = 0.5 * (c0 - c2) / (c0 - 2 * c1 + c2)
        if abs(delta) < 1.0:
            bpm = 60.0 * fps / (best_lag + delta)

    # 半拍不自信时才提八度
    if bpm < 80.0 and bpm * 2.0 <= bpm_max:
        dbl = [s for s in scored if abs(s[1] - bpm * 2.0) < 1.5]
        if dbl and dbl[0][0] > 0.75 * top_score:
            bpm = bpm * 2.0
    return bpm


# ---------------------------------------------------------------- DP 跟拍
def dp_beats(onset: list[float], fps: float, bpm: float, lam: float = 120.0) -> list[float]:
    """Ellis 风格动态规划跟拍，返回拍点时间（秒）。允许局部变速但有平滑惩罚。"""
    n = len(onset)
    if n < 4:
        return []
    P = 60.0 / bpm * fps                                   # 名义拍长（帧）
    lag_min = max(2, int(0.5 * P))
    lag_max = max(lag_min + 1, int(2.0 * P))
    penalty = [0.0] * (lag_max + 1)
    for tau in range(lag_min, lag_max + 1):
        penalty[tau] = lam * (math.log(tau / P) ** 2)
    score = [0.0] * n
    back = [-1] * n
    for i in range(n):
        bestv = 0.0            # 允许从任意拍开始（新链）
        arg = -1
        hi = min(lag_max, i)
        for tau in range(lag_min, hi + 1):
            j = i - tau
            v = score[j] - penalty[tau]
            if v > bestv:
                bestv = v
                arg = j
        score[i] = onset[i] + bestv
        back[i] = arg
    tail_lo = max(0, n - int(2 * P))
    end = tail_lo + max(range(n - tail_lo), key=lambda k: score[tail_lo + k])
    idx = [end]
    while back[idx[-1]] >= 0:
        idx.append(back[idx[-1]])
    idx.reverse()
    times = [i / fps for i in idx]
    return [t for t in times if t >= 0.3]


# ---------------------------------------------------------------- 重音
def pick_accents(onset: list[float], fps: float, min_gap: float = 0.34,
                 quantile: float = 0.62) -> list[dict]:
    """重音 = 起音曲线局部峰，强度 ≥ 分位阈值，且间距 ≥ min_gap。"""
    vals = sorted(onset)
    n = len(vals)
    if n == 0:
        return []
    q_idx = min(n - 1, max(0, int(n * quantile)))
    thr = vals[q_idx]
    cand = []
    for i in range(1, len(onset) - 1):
        if onset[i] >= onset[i - 1] and onset[i] > onset[i + 1] and onset[i] >= thr:
            cand.append((onset[i], i))
    cand.sort(reverse=True)
    picked: list[tuple[float, int]] = []
    for s, i in cand:
        t = i / fps
        if all(abs(t - p[1] / fps) >= min_gap for p in picked):
            picked.append((s, i))
    picked.sort(key=lambda p: p[1])
    return [{"time": round(i / fps, 3), "strength": round(s, 3)} for s, i in picked]


# ---------------------------------------------------------------- 段落结构
def sections(energy: list[float], fps: float, block_s: float = 2.0,
             win_s: float = 6.0, top: int = 8) -> list[dict]:
    """每 block_s 秒一块电平，找前后 win_s 平均电平跳变最大的段落边界。"""
    per = max(1, int(round(fps * block_s)))
    nb = len(energy) // per
    if nb < 4:
        return []
    db = []
    for b in range(nb):
        seg = energy[b * per:(b + 1) * per]
        db.append(10 * math.log10(max(1e-9, sum(seg) / len(seg))))
    half = max(1, int(round(win_s / block_s / 2)))
    jumps = []
    for b in range(half, nb - half):
        prev = sum(db[b - half:b]) / half
        nxt = sum(db[b:b + half]) / half
        jumps.append((abs(nxt - prev), b, nxt - prev))
    jumps.sort(reverse=True)
    picked = []
    for dv, b, signed in jumps:
        if dv < 1.2:
            break
        if all(abs(b - p[1]) >= 3 for p in picked):
            picked.append((dv, b, signed))
    picked.sort(key=lambda p: p[1])
    picked = picked[:top]
    return [{"time": round(b * block_s, 2), "delta_db": round(signed, 1),
             "level_db": round(db[b], 1)} for _, b, signed in picked]


# ---------------------------------------------------------------- 一步到位
def analyze(path: str, bpm_range: tuple[float, float] = (70.0, 190.0),
            min_gap: float = 0.34, quantile: float = 0.62) -> dict:
    """完整分析：BPM / 拍点 / 重音 / 段落。"""
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise VcliError(Codes.MISSING_FILE, f"音频不存在: {p}")
    samples = decode_mono(str(p), SR)
    fps = SR / HOP
    energy = energy_frames(samples)
    dur = len(samples) / SR
    if not energy:
        raise VcliError(Codes.FFMPEG_FAILED, "音频过短或无法解码")
    onset = onset_strength(energy, fps)
    bpm = autocorr_tempo(onset, fps, bpm_min=bpm_range[0], bpm_max=bpm_range[1])
    beats = dp_beats(onset, fps, bpm)
    accents = pick_accents(onset, fps, min_gap, quantile)
    secs = sections(energy, fps)
    # 能量窗口覆盖 [t, t+30ms)，起音跳变出现在窗口起点 → 补回 (WIN-HOP)/SR（约 20ms）
    lead = (WIN - HOP) / float(SR)
    beats = [t + lead for t in beats]
    accents = [{"time": round(a["time"] + lead, 3), "strength": a["strength"]}
               for a in accents]
    return {"ok": True, "path": str(p), "duration": round(dur, 3),
            "bpm": round(bpm, 2), "beat_count": len(beats),
            "beats": [round(t, 3) for t in beats],
            "accents": accents,
            "sections": secs}


def scene_durations_from_beats(beats: list[float], n_scenes: int,
                               duration: float | None = None) -> list[float]:
    """按拍点把全曲切成 N 段建议时长（切点落在拍上，最后一段吃到底）。"""
    n = int(n_scenes)
    if n <= 0 or not beats:
        return []
    if duration is None:
        duration = beats[-1]
    if n == 1:
        return [round(duration, 3)]
    pts = [0.0]
    for k in range(1, n):
        target = duration * k / n
        pts.append(min(beats, key=lambda b: abs(b - target)))
    pts.append(duration)
    return [round(max(0.3, pts[i + 1] - pts[i]), 3) for i in range(n)]

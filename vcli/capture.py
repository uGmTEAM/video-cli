"""屏幕/窗口/区域录制 + 录音（Windows：gdigrab + dshow；Linux：x11grab + pulse）。

- 设备自动识别：``devices()`` 解析 ffmpeg -list_devices，按名称把音频设备分成
  系统声（立体声混音 / Virtual Audio / loopback …）与麦克风两类。
- ``record()`` 组装 ffmpeg 命令；支持全屏 / 指定窗口 / 指定区域、系统声/麦克风/双路混合、
  限时（--duration）与定时启动（--at HH:MM[:SS]）。
- 注意：仅 Windows 支持 dshow 采集；Linux 下用 x11grab + pulse。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import util
from .errors import Codes, VcliError

# 名称里出现这些词 → 视为「系统声/回环」设备
_SYS_KEYS = ("stereo mix", "立体声混音", "what u hear", "waveout", "loopback", "虚拟声",
             "virtual audio", "virtual-audio", "vb-audio", "voicemeeter", "cable output",
             "wave out", "loopback audio")
# 名称里出现这些词 → 视为「麦克风」
_MIC_KEYS = ("麦克风", "microphone", "usb audio", "耳机式麦克风", "mic")


def is_windows() -> bool:
    return os.name == "nt"


def _ffmpeg() -> str:
    ff = util.ffmpeg_bin()
    if not (shutil.which(ff) or os.path.exists(ff)):
        raise VcliError(Codes.DEP_MISSING, "缺少 ffmpeg，录屏/录音需要本机 ffmpeg",
                        hint="安装 ffmpeg 并加入 PATH（Windows 需带 gdigrab/dshow），"
                             "或设 VCLI_FFMPEG 指向 ffmpeg.exe")
    return ff


# ---------------------------------------------------------------- 设备
def devices() -> dict:
    """列出本机采集设备（Windows: dshow），并按用途自动分类。"""
    if not is_windows():
        return {"ok": True, "platform": sys.platform, "video": [], "audio": [],
                "picked": {"system": None, "mic": None},
                "note": "Linux 下请用 x11grab / pulse（--system default）"}
    ff = _ffmpeg()
    try:
        proc = subprocess.run(
            [ff, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise VcliError(Codes.FFMPEG_FAILED, "ffmpeg 列举设备超时")
    text = proc.stderr.decode("utf-8", errors="replace")
    video: list[str] = []
    audio: list[str] = []
    for line in text.splitlines():
        m = re.search(r'"([^"]+)"\s+\((video|audio)\)', line)
        if m:
            (video if m.group(2) == "video" else audio).append(m.group(1))
    video = list(dict.fromkeys(video))
    audio = list(dict.fromkeys(audio))
    picked = pick_audio(audio)
    return {"ok": True, "platform": sys.platform, "video": video, "audio": audio,
            "picked": picked}


def pick_audio(audio: list[str]) -> dict:
    """按名称自动挑 系统声 / 麦克风；挑不到给 None（录音时再报错）。"""
    def is_system(name: str) -> bool:
        low = name.lower()
        if any(k in low for k in ("stereo mix", "立体声混音", "what u hear", "waveout",
                                  "wave out", "loopback")):
            return True
        # "虚拟声卡"类设备只有在名称不像麦克风时才算系统声
        if any(k in low for k in ("virtual audio", "virtual-audio", "vb-audio",
                                  "voicemeeter", "cable output")):
            return not any(m in low for m in ("麦克风", "microphone", "mic"))
        return False

    def is_mic(name: str) -> bool:
        low = name.lower()
        return any(k in low for k in ("麦克风", "microphone", "usb audio", "mic"))

    system = next((a for a in audio if is_system(a)), None)
    mic = next((a for a in audio if is_mic(a) and a != system), None)
    if mic is None:
        mic = next((a for a in audio if a != system), None)
    return {"system": system, "mic": mic}


# ---------------------------------------------------------------- 录制
def _parse_region(region: str) -> tuple[int, int, int, int]:
    try:
        x, y, w, h = [int(v) for v in str(region).replace(" ", "").split(",")]
    except ValueError:
        raise VcliError(Codes.BAD_INPUT, f"--region 需为 x,y,w,h（如 0,0,1280,720），收到: {region}")
    if w <= 0 or h <= 0:
        raise VcliError(Codes.BAD_INPUT, "--region 宽高必须为正")
    return x, y, w, h


def _wait_until(at: str) -> None:
    """等到 HH:MM 或 HH:MM:SS（今天已过则明天）。"""
    parts = str(at).replace("：", ":").split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        raise VcliError(Codes.BAD_INPUT, f"--at 格式应为 HH:MM 或 HH:MM:SS，收到: {at}")
    if len(nums) == 2:
        nums.append(0)
    if len(nums) != 3:
        raise VcliError(Codes.BAD_INPUT, f"--at 格式应为 HH:MM 或 HH:MM:SS，收到: {at}")
    now = datetime.now()
    target = now.replace(hour=nums[0], minute=nums[1], second=nums[2], microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    delay = (target - now).total_seconds()
    if delay > 0:
        util.log(f"定时录制：{delay:.0f}s 后开始（{target:%H:%M:%S}）")
        time.sleep(delay)


def record(mode: str = "screen", out: str | None = None, duration: float = 30.0,
           fps: int = 30, size: str | None = None, title: str | None = None,
           region: str | None = None, audio: str = "none", mic: str | None = None,
           system: str | None = None, at: str | None = None,
           encoder: str | None = None, crf: int = 18,
           dry_run: bool = False) -> dict:
    """组装并执行录屏/录音命令。"""
    ff = _ffmpeg()
    if mode not in ("screen", "window", "region", "audio"):
        raise VcliError(Codes.BAD_INPUT, f"未知 mode: {mode}")
    if duration is not None and float(duration) <= 0:
        raise VcliError(Codes.BAD_INPUT, "--duration 必须大于 0")
    if mode == "window" and not title:
        raise VcliError(Codes.BAD_INPUT, "mode=window 需要 --title")
    if mode == "region" and not region:
        raise VcliError(Codes.BAD_INPUT, "mode=region 需要 --region x,y,w,h")

    # 输出路径
    op = Path(out).expanduser() if out else Path("record.wav" if mode == "audio" else "record.mp4")
    if not op.is_absolute():
        op = (Path.cwd() / op).resolve()
    util.ensure_parent(op)

    # 音频设备解析（自动识别）
    win = is_windows()
    dev_note = {}
    audio_inputs: list[str] = []
    want_audio = audio not in ("none", None)
    if mode == "audio" and not want_audio:
        want_audio = True
        audio = "mic"
    if want_audio:
        if win:
            dv = devices()
            picked = dv["picked"]
            sys_dev = system or picked.get("system")
            mic_dev = mic or picked.get("mic")
            dev_note = {"picked": picked}
            if audio in ("system", "both"):
                if not sys_dev:
                    raise VcliError(Codes.DEP_MISSING,
                                    "未找到系统声设备（立体声混音 / Virtual Audio）；"
                                    "可先在系统启用「立体声混音」，或用 --system 指定",
                                    details={"audio_devices": dv.get("audio", [])})
                audio_inputs.append(sys_dev)
            if audio in ("mic", "both"):
                if not mic_dev:
                    raise VcliError(Codes.DEP_MISSING, "未找到麦克风设备；可用 --mic 指定",
                                    details={"audio_devices": dv.get("audio", [])})
                audio_inputs.append(mic_dev)
        else:
            audio_inputs.append("default")

    # 输入
    args: list[str] = [ff, "-y", "-hide_banner", "-loglevel", "error"]
    video_only = mode != "audio"
    if video_only:
        if win:
            args += ["-f", "gdigrab", "-framerate", str(int(fps))]
            if mode == "window":
                args += ["-i", f"title={title}"]
            elif mode == "region":
                x, y, w, h = _parse_region(region)
                args += ["-offset_x", str(x), "-offset_y", str(y),
                         "-video_size", f"{w}x{h}", "-i", "desktop"]
            else:
                args += ["-i", "desktop"]
        else:
            display = os.environ.get("DISPLAY", ":0")
            if mode == "window":
                raise VcliError(Codes.UNSUPPORTED, "Linux 窗口录制暂不支持，请用 region 或 screen")
            if mode == "region":
                x, y, w, h = _parse_region(region)
                args += ["-f", "x11grab", "-framerate", str(int(fps)),
                         "-video_size", f"{w}x{h}", "-i", f"{display}+{x},{y}"]
            else:
                args += ["-f", "x11grab", "-framerate", str(int(fps)), "-i", display]

    if want_audio:
        if win:
            for d in audio_inputs:
                args += ["-f", "dshow", "-i", f"audio={d}"]
        else:
            args += ["-f", "pulse", "-i", audio_inputs[0]]

    # 输出侧
    if mode == "audio":
        args += ["-vn", "-t", f"{float(duration):.3f}"]
        if op.suffix.lower() == ".wav":
            args += ["-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
        elif op.suffix.lower() == ".mp3":
            args += ["-c:a", "libmp3lame", "-q:a", "2"]
        else:
            args += ["-c:a", "aac", "-b:a", "192k"]
        # 多路输入（both）时混音
        if len(audio_inputs) > 1:
            labels = "".join(f"[{i}:a]" for i in range(len(audio_inputs)))
            args += ["-filter_complex",
                     f"{labels}amix=inputs={len(audio_inputs)}:duration=longest[aout]",
                     "-map", "[aout]"]
        args += [str(op)]
    else:
        v_idx = 0
        n_audio = len(audio_inputs) if want_audio else 0
        if win and mode == "window":
            # gdigrab title 输入下默认只有视频流
            pass
        if n_audio >= 1:
            if n_audio == 1:
                a_idx = 1
                args += ["-map", "0:v", "-map", f"{a_idx}:a", "-c:a", "aac",
                         "-b:a", "192k", "-ar", "48000"]
            else:
                args += ["-filter_complex",
                         f"[1:a][2:a]amix=inputs=2:duration=longest[aout]",
                         "-map", "0:v", "-map", "[aout]", "-c:a", "aac",
                         "-b:a", "192k", "-ar", "48000"]
        else:
            args += ["-an"]
        if size:
            try:
                sw, sh = [int(v) for v in str(size).lower().replace("x", " ").split()[:2]]
            except ValueError:
                raise VcliError(Codes.BAD_INPUT, f"--size 需为 WxH，如 1920x1080，收到: {size}")
            args += ["-vf", f"scale={sw}:{sh}"]
        enc = encoder or "libx264"
        vargs = ["-t", f"{float(duration):.3f}"]
        if enc == "libx264":
            vargs += ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(int(crf))]
        elif enc == "h264_mf":
            vargs += ["-c:v", "h264_mf"]
        else:
            vargs += ["-c:v", enc]
        vargs += ["-pix_fmt", "yuv420p", "-movflags", "+faststart",
                  "-r", str(int(fps)), str(op)]
        args += vargs

    res = {"ok": True, "output": str(op), "mode": mode, "duration": float(duration),
           "fps": int(fps), "audio": audio, "cmd": args, "dry_run": bool(dry_run),
           "encoder": (encoder or ("libx264" if mode != "audio" else None))}
    if dev_note:
        res["devices"] = dev_note
    if dry_run:
        return res
    if at:
        _wait_until(at)

    def _run(cmd_args: list[str]):
        try:
            p = subprocess.run(cmd_args, capture_output=True,
                               timeout=max(60.0, float(duration) + 30.0))
        except subprocess.TimeoutExpired:
            raise VcliError(Codes.FFMPEG_FAILED, "录制超时（ffmpeg 未在预期时间内退出）")
        return p

    proc = _run(args)
    # 本机 ffmpeg 没有可用的 libx264（如部分定制构建）时，Windows 回退 h264_mf 再试一次
    if proc.returncode != 0 and mode != "audio" and encoder is None and is_windows():
        err0 = proc.stderr.decode("utf-8", errors="replace")
        if "libx264" in err0 or "crf" in err0:
            retry: list[str] = []
            i = 0
            while i < len(args):
                if args[i] in ("-c:v",):
                    retry += ["-c:v", "h264_mf"]
                    i += 2
                elif args[i] in ("-preset", "-crf"):
                    i += 2
                elif args[i] == "-t" and mode != "audio":
                    retry += [args[i], args[i + 1]]
                    i += 2
                else:
                    retry.append(args[i])
                    i += 1
            util.log("libx264 不可用，回退 h264_mf 重试录制")
            proc = _run(retry)
            if proc.returncode == 0:
                args = retry
                res["cmd"] = args
                res["encoder"] = "h264_mf"
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace")[-600:]
        raise VcliError(Codes.FFMPEG_FAILED, "录制失败", details=err)
    try:
        info = util.probe(op)
    except Exception:  # 没有 ffprobe 也能返回文件本身
        info = {}
    res.update({"size": info.get("size", op.stat().st_size if op.exists() else 0),
                "media": info})
    if args != res.get("cmd"):
        res["cmd"] = args
    return res

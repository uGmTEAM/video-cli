"""命令行入口：所有子命令都支持 --json，输出供 AI 直接解析。"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

from . import actions, llm, spec, util
from .errors import Codes, VcliError
from .render import render as render_video


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="video",
        description="video-cli：面向 AI 的 Linux 命令行视频制作工具（ffmpeg + ASS）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n  video render job.json --json\n  video demo --out demo.mp4\n  video doctor --json",
    )
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--json", action="store_true", help="输出单行 JSON 结果")
        sp.add_argument("--verbose", action="store_true", help="输出 ffmpeg 完整日志")
        return sp

    r = add("render", "按 job.json 渲染成片")
    r.add_argument("job")
    r.add_argument("--out")
    r.add_argument("--workdir")
    r.add_argument("--dry-run", action="store_true", help="只输出将要执行的命令，不渲染")
    r.add_argument("--keep-work", action="store_true", help="保留中间文件")
    r.add_argument("--resume", action="store_true", help="从 workdir/timeline.json 恢复，跳过已完成切片")
    r.add_argument("--write-job", action="store_true", help="把 bars/snap 卡点后的 duration 写回 job.json")

    pr = add("probe", "读取媒体信息")
    pr.add_argument("path")

    f = add("fonts", "列出可用字体")
    f.add_argument("--dir", action="append", default=[], help="额外字体目录，可重复")

    fr = add("frames", "按时间点抽帧")
    fr.add_argument("path")
    fr.add_argument("--at", required=True, help="秒或时间点，逗号分隔，如 1,2.5,00:00:04")
    fr.add_argument("--out", required=True)

    c = add("cover", "生成封面图（可加标题）")
    c.add_argument("path")
    c.add_argument("--out")
    c.add_argument("--at", default="0")
    c.add_argument("--width", type=int)
    c.add_argument("--title")
    c.add_argument("--subtitle")
    c.add_argument("--font-dir")
    c.add_argument("--dim", type=float, default=0.25, help="标题模式下背景压暗程度 0-0.9")

    g = add("gif", "导出 GIF")
    g.add_argument("path")
    g.add_argument("--out")
    g.add_argument("--start", default="0")
    g.add_argument("--end")
    g.add_argument("--fps", type=int, default=12)
    g.add_argument("--width", type=int, default=480)

    d = add("download", "用 yt-dlp 下载素材")
    d.add_argument("url")
    d.add_argument("--out", default="downloads")
    d.add_argument("--quality", default="1080", help="限制高度，如 1080/720")
    d.add_argument("--audio-only", action="store_true")

    t = add("tts", "调用外部 TTS 接口生成配音")
    t.add_argument("text")
    t.add_argument("--out", required=True)
    t.add_argument("--voice")
    t.add_argument("--speed", type=float, default=1.0)
    t.add_argument("--format", default="mp3")
    t.add_argument("--url")
    t.add_argument("--token")

    a = add("asr", "调用外部 ASR 接口生成字幕")
    a.add_argument("path")
    a.add_argument("--out", required=True, help="输出 .srt")
    a.add_argument("--language", default="auto")
    a.add_argument("--url")
    a.add_argument("--token")

    b = add("beat", "检测音频 BPM / 节拍点，可选给 N 幕的建议时长（扩展 audio_beatmatch）")
    b.add_argument("path")
    b.add_argument("--scenes", type=int, default=0, help="给出 N 个场景的建议时长")
    b.add_argument("--threshold-db", type=float, default=-35.0, help="起音检测 RMS 阈值")

    se = add("select", "从目录自动挑选素材生成 scenes（扩展 scene_selector）")
    se.add_argument("dirs", nargs="+")
    se.add_argument("--count", type=int, default=5)
    se.add_argument("--duration", type=float, default=None, help="总时长（秒），均分给各幕")
    se.add_argument("--aspect", default=None, help="目标比例，如 16:9 / 9:16")
    se.add_argument("--out", default=None, help="把 scenes 写成 JSON 文件")

    ac = add("autocrop", "检测主体位置并输出 autocrop 滤镜串（扩展 autocrop，需 ultralytics）")
    ac.add_argument("path")
    ac.add_argument("--width", type=int, default=1080)
    ac.add_argument("--height", type=int, default=1920)

    sn = add("snap", "把 bars/snap 卡点结果写回 job.json")
    sn.add_argument("job")
    sn.add_argument("--out", help="输出到另一个文件（默认原地写回）")
    sn.add_argument("--recompute", action="store_true", help="忽略分析缓存重新分析")

    pl = add("plan", "音频 + 图片库 → 可渲染 job.json（按拍点分幕；可选自动 pulse/特效/文件名文字）")
    pl.add_argument("audio")
    pl.add_argument("--images", nargs="+", required=True, help="图片目录或文件列表（按文件名排序）")
    pl.add_argument("--count", type=int, default=0)
    pl.add_argument("--bars", type=float, default=None, help="每幕小节数")
    pl.add_argument("--beats-per-bar", type=int, default=4)
    pl.add_argument("--duration", type=float, default=None)
    pl.add_argument("--fps", type=int, default=30)
    pl.add_argument("--preset", default="1080p")
    pl.add_argument("--out", required=True)
    pl.add_argument("--no-pulse", action="store_true")
    pl.add_argument("--fx", action="store_true")
    pl.add_argument("--no-auto-text", action="store_true")
    pl.add_argument("--allow-repeat", action="store_true")

    an = add("analyze", "音频分析：BPM / DP 拍点 / 重音 / 段落结构（纯标准库 + ffmpeg）")
    an.add_argument("path")
    an.add_argument("--scenes", type=int, default=0, help="按拍点给出 N 段建议时长")
    an.add_argument("--bpm-min", type=float, default=70.0)
    an.add_argument("--bpm-max", type=float, default=190.0)
    an.add_argument("--min-gap", type=float, default=0.34, help="重音最小间隔（秒）")
    an.add_argument("--quantile", type=float, default=0.62, help="重音强度分位阈值 0-1")

    au = add("audio", "从视频/音频抽音轨（wav/mp3/m4a）")
    au.add_argument("path")
    au.add_argument("--out")
    au.add_argument("--sr", type=int, default=44100)
    au.add_argument("--channels", type=int, default=2)

    rec = add("record", "录屏/录音（Windows：gdigrab + dshow，设备自动识别）")
    rec.add_argument("--mode", choices=["screen", "window", "region", "audio"], default="screen")
    rec.add_argument("--out")
    rec.add_argument("--duration", type=float, default=30.0)
    rec.add_argument("--fps", type=int, default=30)
    rec.add_argument("--size", help="输出分辨率 WxH")
    rec.add_argument("--title", help="窗口标题（mode=window）")
    rec.add_argument("--region", help="x,y,w,h（mode=region）")
    rec.add_argument("--audio", choices=["none", "system", "mic", "both"], default="none")
    rec.add_argument("--mic", help="麦克风设备名（默认自动识别）")
    rec.add_argument("--system", help="系统声设备名（默认自动识别）")
    rec.add_argument("--at", help="定时启动 HH:MM[:SS]")
    rec.add_argument("--encoder", default=None, help="视频编码器（默认 libx264；本机不可用时 Windows 自动回退 h264_mf）")
    rec.add_argument("--crf", type=int, default=18)
    rec.add_argument("--dry-run", action="store_true", help="只打印 ffmpeg 命令，不录")
    add("devices", "列出可用采集设备（dshow 视频/音频，并自动分类）")

    add("extensions", "列出可选扩展模块与可用状态")

    dr = add("draw", "静态绘图：画布尺寸 + 背景 + 文字 / 贴图 / 矢量形状 → PNG / JPG / WebP")
    dr.add_argument("spec", nargs="?", help="draw spec JSON 文件")
    dr.add_argument("--out", help="输出文件（.png/.jpg/.webp；缺省用 spec.output 或 draw.png）")
    dr.add_argument("--width", type=int, help="覆盖画布宽度")
    dr.add_argument("--height", type=int, help="覆盖画布高度")
    dr.add_argument("--example", action="store_true", help="打印示例 spec")
    dr.add_argument("--dry-run", action="store_true", help="只打印 ffmpeg 命令，不生成")

    demo = add("demo", "生成一条示例视频（无需素材）")
    demo.add_argument("--out", default="demo.mp4")

    ini = add("init", "生成 job.json 模板")
    ini.add_argument("directory", nargs="?", default=".")

    add("doctor", "检查 ffmpeg/字体/依赖")
    add("schema", "打印 job.json 的 JSON Schema")
    return p


def _times(values: str) -> list[float]:
    return [util.parse_time(x) for x in values.split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    util.VERBOSE = bool(args.verbose)
    json_mode = bool(getattr(args, "json", False))
    try:
        result = dispatch(args)
    except VcliError as err:
        return _fail(err, json_mode)
    except KeyboardInterrupt:
        err = VcliError(Codes.INTERNAL, "已中断")
        return _fail(err, json_mode)
    except Exception as exc:  # noqa: BLE001
        if util.VERBOSE:
            import traceback
            traceback.print_exc()
        err = VcliError(Codes.INTERNAL, f"{type(exc).__name__}: {exc}")
        return _fail(err, json_mode)

    if json_mode:
        print(json.dumps(result, ensure_ascii=False))
    else:
        _human(args, result)
    return 0


def dispatch(args) -> dict:
    cmd = args.command
    if cmd == "render":
        job, job_path = spec.load_job(args.job)
        if args.write_job:
            from . import beatsync
            beatsync.write_back(job_path)
        return render_video(job, out=args.out, workdir=args.workdir,
                            json_mode=args.json, dry_run=args.dry_run,
                            keep_work=args.keep_work, resume=args.resume)
    if cmd == "probe":
        return actions.probe_file(args.path)
    if cmd == "fonts":
        fams = util.font_families(args.dir)
        return {"ok": True, "count": len(fams), "fonts": fams}
    if cmd == "frames":
        return actions.frames(args.path, _times(args.at), args.out)
    if cmd == "cover":
        return actions.cover(args.path, args.out, util.parse_time(args.at), args.width,
                             args.title, args.subtitle, None, args.font_dir, args.dim)
    if cmd == "gif":
        return actions.gif(args.path, args.out, util.parse_time(args.start),
                           util.parse_time(args.end) if args.end else None,
                           args.fps, args.width)
    if cmd == "download":
        return actions.download(args.url, args.out, args.quality, args.audio_only)
    if cmd == "tts":
        return llm.tts(args.text, Path(args.out).expanduser().resolve(), voice=args.voice,
                       speed=args.speed, fmt=args.format, url=args.url, token=args.token)
    if cmd == "asr":
        data = llm.asr(Path(args.path).expanduser().resolve(), language=args.language,
                       url=args.url, token=args.token)
        out = Path(args.out).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(data["srt"], encoding="utf-8")
        return {"ok": True, "output": str(out), "segments": data.get("segments")}
    if cmd == "demo":
        return actions.demo(args.out)
    if cmd == "init":
        return actions.init(args.directory)
    if cmd == "doctor":
        return actions.doctor()
    if cmd == "schema":
        return json.loads(_schema_path().read_text(encoding="utf-8"))
    if cmd == "beat":
        from . import ext_cli
        return ext_cli.beat(args.path, args.scenes, args.threshold_db)
    if cmd == "select":
        from . import ext_cli
        return ext_cli.select(args.dirs, args.count, args.duration, args.aspect, args.out)
    if cmd == "autocrop":
        from . import ext_cli
        return ext_cli.autocrop(args.path, args.width, args.height)
    if cmd == "extensions":
        from . import ext_cli
        return ext_cli.status()
    if cmd == "draw":
        from . import draw as drawer
        if args.example or not args.spec:
            if not args.example and not args.spec:
                raise VcliError(Codes.BAD_INPUT, "需要 draw spec 文件（或用 --example 查看示例）")
            return drawer.example()
        return drawer.draw_file(args.spec, out=args.out, width=args.width, height=args.height,
                                dry_run=args.dry_run)
    if cmd == "analyze":
        from . import audio_analysis as aa
        res = aa.analyze(args.path, bpm_range=(args.bpm_min, args.bpm_max),
                         min_gap=args.min_gap, quantile=args.quantile)
        if args.scenes and args.scenes > 0:
            res["scene_count"] = args.scenes
            res["scene_durations"] = aa.scene_durations_from_beats(
                res["beats"], args.scenes, res["duration"])
        return res
    if cmd == "snap":
        from . import beatsync
        return beatsync.write_back(args.job, args.out, args.recompute)
    if cmd == "plan":
        from . import plan as planner
        return planner.plan(args.audio, args.images, args.out, count=args.count, bars=args.bars,
                            beats_per_bar=args.beats_per_bar, duration=args.duration,
                            fps=args.fps, preset=args.preset, pulse=not args.no_pulse,
                            fx=args.fx, auto_text=not args.no_auto_text,
                            allow_repeat=args.allow_repeat)
    if cmd == "audio":
        from . import audio_analysis as aa
        return aa.extract_audio(args.path, args.out, args.sr, args.channels)
    if cmd == "record":
        from . import capture
        return capture.record(mode=args.mode, out=args.out, duration=args.duration,
                              fps=args.fps, size=args.size, title=args.title,
                              region=args.region, audio=args.audio, mic=args.mic,
                              system=args.system, at=args.at, encoder=args.encoder,
                              crf=args.crf, dry_run=args.dry_run)
    if cmd == "devices":
        from . import capture
        return capture.devices()
    raise VcliError(Codes.BAD_INPUT, f"未知命令: {cmd}")


def _schema_path() -> Path:
    """在几种可能的安装布局里找 job.schema.json（源码树 / 发行包 / 容器）。"""
    here = Path(__file__).resolve().parent
    cands = [
        here.parent / "schema" / "job.schema.json",
        here / "schema" / "job.schema.json",
        here.parent / "job.schema.json",
        here.parent.parent / "schema" / "job.schema.json",
        Path.cwd() / "schema" / "job.schema.json",
    ]
    for p in cands:
        if p.exists():
            return p
    raise VcliError(Codes.MISSING_FILE, f"schema 文件缺失: {cands[0]}")


def _fail(err: VcliError, json_mode: bool) -> int:
    if json_mode:
        print(json.dumps({"ok": False, "error": err.to_dict()}, ensure_ascii=False))
    else:
        print(f"[{err.code}] {err.message}", file=sys.stderr)
        if err.hint:
            print(f"提示: {err.hint}", file=sys.stderr)
        if err.details:
            detail = err.details if isinstance(err.details, str) else json.dumps(err.details, ensure_ascii=False, indent=2)
            print(detail, file=sys.stderr)
    return 1


def _human(args, res: dict) -> None:
    cmd = args.command
    if cmd == "render":
        if res.get("dry_run"):
            print(f"dry-run: {res['output']}  {res['width']}x{res['height']}  {res['duration']}s")
            for item in res.get("commands", []):
                print(f"\n# {item['phase']} (cwd={item['cwd']})")
                print(shlex.join(item["cmd"]))
            return
        mb = res.get("size", 0) / 1024 / 1024
        print(f"完成: {res['output']}")
        print(f"  {res['width']}x{res['height']}  {res['fps']}fps  {res['duration']}s  {mb:.2f}MB  "
              f"{res['scenes']} 场景  音频={'有' if res['has_audio'] else '无'}")
        return
    if cmd == "fonts":
        print(f"共 {res['count']} 个字体族：")
        for name in res["fonts"]:
            print(f"  {name}")
        return
    if cmd == "probe":
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if cmd == "doctor":
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if cmd == "schema":
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if cmd == "frames":
        print(f"抽出 {res['count']} 帧 -> {res['outdir']}")
        for f in res["frames"]:
            print(f"  {f}")
        return
    if cmd == "demo":
        print(f"示例视频: {res['output']}")
        print(f"job 模板: {res['job']}")
        return
    if cmd == "init":
        print(f"已生成: {res['job']}")
        print(f"字幕后: {res['srt']}")
        print(f"素材目录: {res['assets']}")
        print(res["next"])
        return
    if cmd == "asr":
        print(f"已写入: {res['output']}")
        return
    if cmd == "beat":
        print(f"BPM {res['bpm']}  时长 {res['duration']}s  起音 {res['beat_count']} 个")
        if res.get("scene_durations"):
            print("场景建议时长: " + ", ".join(f"{d:.2f}" for d in res["scene_durations"]))
        return
    if cmd == "select":
        print(f"选中 {res['count']} 个素材")
        for s in res["scenes"]:
            print(f"  {s.get('src')}")
        if res.get("output"):
            print(f"已写入: {res['output']}")
        return
    if cmd == "autocrop":
        print(res.get("filter") or "(空)")
        return
    if cmd == "extensions":
        for name, info in res["extensions"].items():
            mark = "✓" if info.get("ready") else "✗"
            print(f"  {mark} {name:24s} [{info.get('kind')}] {info.get('desc')}")
        return
    if cmd == "snap":
        if res.get("changed"):
            print(f"已写回: {res['job']}  bpm={res.get('bpm')}  调整 {len(res.get('notes') or [])} 处")
        else:
            print("没有 bars/snap，无需写回")
        return
    if cmd == "plan":
        print(f"已生成: {res['output']}  {res['scenes']} 幕  {res['duration']}s  bpm={res['bpm']}")
        return
    if cmd == "draw":
        if res.get("example"):
            print(json.dumps(res["spec"], ensure_ascii=False, indent=2))
            return
        if res.get("dry_run"):
            print(shlex.join(res["cmd"]))
            return
        kb = res.get("size", 0) / 1024.0
        print(f"已生成: {res['output']}  {res['width']}x{res['height']}  {kb:.0f}KB  {res['layers']} 图层")
        return
    if cmd == "analyze":
        print(f"时长 {res['duration']}s  BPM {res['bpm']}  拍点 {res['beat_count']}  "
              f"重音 {len(res['accents'])}  段落 {len(res['sections'])}")
        if res.get("scene_durations"):
            print("场景建议时长: " + ", ".join(f"{d:.2f}" for d in res["scene_durations"]))
        return
    if cmd == "record":
        print(shlex.join(res["cmd"]))
        if res.get("dry_run"):
            return
        mb = res.get("size", 0) / 1024 / 1024
        print(f"完成: {res['output']}  {mb:.2f}MB")
        return
    if cmd == "devices":
        print("视频设备: " + (", ".join(res.get("video") or []) or "(无)"))
        print("音频设备: " + (", ".join(res.get("audio") or []) or "(无)"))
        pk = res.get("picked") or {}
        print(f"自动识别: 系统声={pk.get('system')}  麦克风={pk.get('mic')}")
        return
    for key in ("output", "outdir"):
        if res.get(key):
            print(f"输出: {res[key]}")
            break
    for key in ("duration", "size", "count"):
        if res.get(key) is not None:
            print(f"{key}: {res[key]}")

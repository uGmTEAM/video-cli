"""ASS 字幕/标题生成：把 job.json 中的文字与 SRT 统一转成 ASS，交给 libass 烧录。"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from .errors import Codes, VcliError
from .util import ass_time, hex_to_ass, srt_time_to_sec

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{size},{primary},&H000000FF,{outline_color},&H00000000,{bold},{italic},0,0,100,100,0,0,1,{outline},{shadow},2,{ml},{mr},{mv},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _escape(text: str) -> str:
    text = text.replace("\\", "\\\u200b").replace("{", "｛").replace("}", "｝")
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\N")


def _cells(ch: str) -> float:
    if ch in " \t":
        return 0.5
    return 1.0 if unicodedata.east_asian_width(ch) in ("W", "F", "A") else 0.55


def wrap_text(text: str, max_cells: int) -> str:
    """按显示宽度折行，保留手动换行。"""
    out: list[str] = []
    for para in text.split("\n"):
        line, width = "", 0.0
        for ch in para:
            w = _cells(ch)
            if width + w > max_cells and line:
                out.append(line.rstrip())
                line, width = ch, w
            else:
                line += ch
                width += w
        out.append(line.rstrip())
    return "\n".join(out)


def _style_tags(style: dict, inline: dict, opacity: float) -> str:
    s = {**style, **{k: v for k, v in inline.items() if v is not None}}
    tags = []
    if s.get("font"):
        tags.append(f"\\fn{s['font']}")
    if s.get("size"):
        tags.append(f"\\fs{int(round(float(s['size'])))}")
    if s.get("color"):
        tags.append(f"\\c{hex_to_ass(s['color'])}&")
    if s.get("outline_color"):
        tags.append(f"\\3c{hex_to_ass(s['outline_color'])}&")
    if s.get("outline") is not None:
        tags.append(f"\\bord{float(s['outline']):.1f}")
    if s.get("shadow") is not None:
        tags.append(f"\\shad{float(s['shadow']):.1f}")
    if s.get("bold"):
        tags.append("\\b1")
    elif "bold" in inline and inline.get("bold") is False:
        tags.append("\\b0")
    if s.get("italic"):
        tags.append("\\i1")
    if s.get("line_spacing"):
        tags.append(f"\\fsp{max(0.0, (float(s['line_spacing']) - 1) * float(s.get('size', 60))):.1f}")
    alpha = int(round((1.0 - max(0.0, min(1.0, opacity))) * 255))
    if alpha:
        tags.append(f"\\alpha&H{alpha:02X}&")
    return "".join(tags)


def _anchor(pos, width: int, height: int, margin: int) -> tuple[int, int, int]:
    """返回 (x, y, ass_alignment)。"""
    if isinstance(pos, (list, tuple)) and len(pos) == 2:
        return int(pos[0]), int(pos[1]), 5
    p = str(pos or "center").strip().lower().replace("_", "-")
    table = {
        "center": (width // 2, height // 2, 5),
        "top": (width // 2, margin, 8),
        "bottom": (width // 2, height - margin, 2),
        "top-left": (margin, margin, 7),
        "top-right": (width - margin, margin, 9),
        "bottom-left": (margin, height - margin, 1),
        "bottom-right": (width - margin, height - margin, 3),
        "center-left": (margin, height // 2, 4),
        "center-right": (width - margin, height // 2, 6),
    }
    if p in table:
        return table[p]
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$", p)
    if m:
        return int(float(m.group(1))), int(float(m.group(2))), 5
    return table["center"]


def _bgr(color: str) -> str:
    """'#RRGGBB' -> '&HBBGGRR&'（ASS 绘图 \\c 用）。"""
    c = str(color).strip().lstrip("#")
    if len(c) == 8:
        c = c[2:]
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) != 6:
        c = "FFFFFF"
    return f"&H{c[4:6]}{c[2:4]}{c[0:2]}&"


def _draw_bar(lines: list[str], dur: float, x: int, y: int, bw: int, bh: int,
              color: str, alpha: int) -> None:
    """一条矩形（ASS 绘图模式）。"""
    lines.append(
        f"Dialogue: 0,{ass_time(0)},{ass_time(dur)},Default,,0,0,0,,"
        f"{{\\an4\\pos({x},{y})\\p1\\c{color}\\alpha&H{alpha:02X}&}}"
        f"m 0 0 l {bw} 0 l {bw} {bh} l 0 {bh}")


def _timeline(lines: list[str], scene: dict, style: dict, width: int, height: int) -> None:
    """顶栏时间轴：底轨 + 随本幕推进的进度条 + 当前年份刻度。

    由 job 顶层 text_style.timeline 开启：
      {"x0": 230, "y": 58, "w": 1460, "height": 3, "label_size": 22,
       "track_color": "#8DA0B8", "progress_color": "#E9F0F9", "tick_color": "#FFFFFF"}
    场景可通过 "_timeline_skip": true 跳过绘制；"_start"/"_total" 由 render.plan 注入。
    """
    tl = style.get("timeline") or {}
    if not tl or scene.get("_timeline_skip"):
        return
    start, total = scene.get("_start"), scene.get("_total")
    dur = float(scene.get("duration") or 0)
    if start is None or not total or total <= 0 or dur <= 0:
        return
    x0 = int(tl.get("x0", 210))
    y0 = int(tl.get("y", 56))
    bw = int(tl.get("w", width - 2 * x0))
    bh = int(tl.get("height", 3))
    track_c = _bgr(tl.get("track_color", "#8DA0B8"))
    prog_c = _bgr(tl.get("progress_color", "#E3ECF7"))
    tick_c = _bgr(tl.get("tick_color", "#FFFFFF"))

    r0 = max(0.0, min(1.0, float(start) / float(total)))
    r1 = max(r0, min(1.0, (float(start) + dur) / float(total)))

    _draw_bar(lines, dur, x0, y0, bw, bh, track_c, 0x9A)          # 底轨（半透明）
    # 进度：以 an4 锚左，用 fscx 从 r0 拉到 r1
    f0, f1 = max(0.1, r0 * 100), max(0.1, r1 * 100)
    lines.append(
        f"Dialogue: 0,{ass_time(0)},{ass_time(dur)},Default,,0,0,0,,"
        f"{{\\an4\\pos({x0},{y0})\\p1\\c{prog_c}\\fscx{f0:.1f}\\t(0,{int(dur*1000)},\\fscx{f1:.1f})}}"
        f"m 0 0 l {bw} 0 l {bw} {bh} l 0 {bh}")
    # 播放头（跟随进度移动的小方块）
    lines.append(
        f"Dialogue: 0,{ass_time(0)},{ass_time(dur)},Default,,0,0,0,,"
        f"{{\\an4\\pos({x0},{y0 - 4})\\p1\\c{tick_c}\\move({x0},{y0 - 4},"
        f"{x0 + int((r1 - r0) * bw)},{y0 - 4},0,{int(dur*1000)})}}"
        f"m 0 -4 l 2 -4 l 2 {bh + 8} l 0 {bh + 8}")

    # 当前年份（取自本幕 texts 里的 4 位年份，或“未来”）
    label = ""
    for t in scene.get("texts") or []:
        c = str(t.get("content") or "")
        if re.fullmatch(r"\d{4}", c) or c in ("未来",):
            label = c
            break
    if label:
        lines.append(
            f"Dialogue: 0,{ass_time(0)},{ass_time(dur)},Default,,0,0,0,,"
            f"{{\\an6\\pos({x0 - 18},{y0 + 2})\\fs{tl.get('label_size', 24)}\\c{track_c}"
            f"\\bord0\\shad0\\fn{style.get('font', 'Noto Sans CJK SC')}}}{_escape(label)}")


def _char_fade(lines: list[str], content: str, start: float, end: float,
               tags: str, x: int, y: int, an: int, item: dict) -> None:
    """逐字快速淡入：每个字用自己的 \\alpha + \\t 独立淡入，全部字最终常显。

    可调字段（texts[] 里）：
      char_gap       相邻两字开始淡入的间隔，毫秒，默认 45；设 0 则整行同时出现
      char_fade_dur  单字淡入时长，毫秒，默认 90
      fade_out_at    相对本条文字起点的淡出起点，秒；不设则无淡出
      fade_out_dur   淡出时长，毫秒，默认 300
    多行文本（含 \n）退回普通 fade（逐字定位在单行里才可靠）。
    """
    if "\n" in content:
        lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Default,,0,0,0,,"
                     f"{{{tags}\\an{an}\\pos({x},{y})\\fad(350,350)}}{_escape(content)}")
        return

    # 注意：不能用 `or 45`——char_gap=0 是合法值（整行同时出现），会被 falsy 判定吃掉
    gap = 45.0 if item.get("char_gap") is None else max(0.0, float(item["char_gap"]))
    fdur = 90.0 if item.get("char_fade_dur") is None else max(1.0, float(item["char_fade_dur"]))
    fo_at = item.get("fade_out_at")
    fo_dur = max(1.0, float(item.get("fade_out_dur") or 300))
    fo_out = ""
    if fo_at is not None:
        a = int(round(float(fo_at) * 1000))
        b = int(round(a + fo_dur))
        fo_out = f"\\t({a},{b},\\alpha&HFF&)"

    chars = list(content)
    n = len(chars)
    span = gap * max(0, n - 1) + fdur
    limit = max(120.0, (end - start) * 1000 * 0.7)
    if span > limit:
        k = limit / span
        gap, fdur = gap * k, fdur * k

    body = []
    for i, ch in enumerate(chars):
        t1 = int(round(i * gap))
        t2 = int(round(t1 + fdur))
        body.append(f"{{\\alpha&HFF&\\t({t1},{t2},\\alpha&H00&){fo_out}}}{_escape(ch)}")
    lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Default,,0,0,0,,"
                 f"{{{tags}\\an{an}\\pos({x},{y})}}{''.join(body)}")


def _flash(lines: list[str], scene: dict, width: int, height: int) -> None:
    """节拍闪白：每个重音一条全屏白幕 Dialogue，起始半透明后淡出。

    scene.beat_fx.flash = {"color": "#FFFFFF", "opacity": 0.35, "dur": 0.12,
                           "hits": [[t, 0..1], ...] | "times": [t, ...]}
    没给 hits/times 时回落到 scene.pulse 的 hits/times。
    """
    fx = scene.get("beat_fx") or {}
    fl = fx.get("flash")
    if not fl:
        return
    pulse = scene.get("pulse") or {}
    hits = fl.get("hits") or pulse.get("hits") or []
    times = fl.get("times") or pulse.get("times") or []
    if hits:
        if fl.get("hits"):
            pts = [(float(h[0]), float(h[1])) for h in hits]
        else:
            cap = float(pulse.get("cap") or 1.0) or 1.0
            pts = [(float(h[0]), float(h[1]) / cap) for h in hits]
    else:
        pts = [(float(t), 1.0) for t in times]
    if not pts:
        return
    color = _bgr(fl.get("color", "#FFFFFF"))
    op = max(0.0, min(1.0, float(fl.get("opacity") or 0.35)))
    fdur = max(0.03, float(fl.get("dur") or 0.12))
    a0 = int(round((1.0 - op) * 255))
    scene_dur = float(scene.get("duration") or 0)
    for t, s in pts[:48]:
        t = float(t)
        end = min(scene_dur, t + fdur)
        if end <= t:
            continue
        a = max(0, min(255, int(round(a0 * max(0.2, min(1.0, s))))))
        ms = int(round(fdur * 1000))
        lines.append(
            f"Dialogue: 0,{ass_time(t)},{ass_time(end)},Default,,0,0,0,,"
            f"{{\\an7\\pos(0,0)\\p1\\c{color}\\alpha&H{a:02X}&\\t(0,{ms},\\alpha&HFF&)}}"
            f"m 0 0 l {width} 0 l {width} {height} l 0 {height}")


def scene_text_ass(path: Path, scene: dict, width: int, height: int, style: dict) -> None:
    """为单个场景生成标题 ASS，时间相对场景起点。"""
    lines = [HEADER.format(
        w=width, h=height,
        font=style.get("font", "Noto Sans CJK SC"), size=int(style.get("size", 64)),
        primary=hex_to_ass(style.get("color", "#FFFFFF")),
        outline_color=hex_to_ass(style.get("outline_color", "#000000")),
        bold=-1 if style.get("bold", True) else 0,
        italic=-1 if style.get("italic") else 0,
        outline=float(style.get("outline", 2)), shadow=float(style.get("shadow", 0)),
        ml=int(style.get("margin", 80)), mr=int(style.get("margin", 80)),
        mv=int(style.get("margin", 80)),
    )]
    dur = float(scene.get("duration") or 0)
    _timeline(lines, scene, style, width, height)
    _flash(lines, scene, width, height)
    for item in scene.get("texts") or []:
        start = float(item.get("start") or 0)
        end = item.get("end")
        if end is None:
            _d = item.get("duration")
            end = min(dur, start + float(_d)) if _d is not None else dur
        else:
            end = min(dur, float(end))
        if end <= start:
            continue
        content = wrap_text(str(item.get("content") or ""), int(item.get("max_chars") or 22))
        inline = {k: item.get(k) for k in ("font", "size", "color", "outline", "outline_color",
                                           "bold", "italic", "line_spacing")}
        # texts[].style 若为 dict，作为逐条样式覆盖（item 自身字段优先）
        _st = item.get("style")
        if isinstance(_st, dict):
            inline = {**_st, **{k: v for k, v in inline.items() if v is not None}}
        opacity = float(item.get("opacity", 1.0))
        tags = _style_tags(style, inline, opacity)
        x, y, an = _anchor(item.get("pos"), width, height, int(item.get("margin", style.get("margin", 80))))
        anim = item.get("anim") or "fade"
        adur = float(item.get("anim_duration") or 0.5)
        if anim == "typewriter":
            _typewriter(lines, content, start, end, tags, x, y, an, adur)
            continue
        if anim == "char_fade":
            _char_fade(lines, content, start, end, tags, x, y, an, item)
            continue
        move = ""
        if anim == "fade_up":
            move = f"\\move({x},{y + 48},{x},{y},0,{int(adur * 1000)})"
        elif anim == "fade_down":
            move = f"\\move({x},{y - 48},{x},{y},0,{int(adur * 1000)})"
        elif anim == "slide_left":
            move = f"\\move({x + 90},{y},{x},{y},0,{int(adur * 1000)})"
        elif anim == "slide_right":
            move = f"\\move({x - 90},{y},{x},{y},0,{int(adur * 1000)})"
        fade = "\\fad(350,350)" if anim != "none" else ""
        lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Default,,0,0,0,,"
                     f"{{{tags}\\an{an}\\pos({x},{y}){move}{fade}}}{_escape(content)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _typewriter(lines: list[str], content: str, start: float, end: float,
                tags: str, x: int, y: int, an: int, adur: float) -> None:
    plain = content.replace("\n", "")
    total = max(0.3, min(adur, end - start))
    n = max(1, len(plain))
    step = total / n
    for k in range(1, n + 1):
        seg_start = start + step * (k - 1)
        shown = _escape(plain[:k])
        lines.append(f"Dialogue: 0,{ass_time(seg_start)},{ass_time(end)},Default,,0,0,0,,"
                     f"{{{tags}\\an{an}\\pos({x},{y})}}{shown}")


def parse_srt(text: str) -> list[dict]:
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n\s*\n", text.strip())
    out = []
    for block in blocks:
        rows = [r for r in block.split("\n") if r.strip()]
        if not rows:
            continue
        idx = 0
        if not re.search(r"\d+:\d+:\d+", rows[0]) and len(rows) > 1:
            idx = 1
        m = re.search(r"(\d+:\d+:\d+[,.]\d+)\s*-->\s*(\d+:\d+:\d+[,.]\d+)", rows[idx])
        if not m:
            continue
        body = "\n".join(rows[idx + 1:]).strip()
        body = re.sub(r"<[^>]+>", "", body)
        if not body:
            continue
        out.append({"start": srt_time_to_sec(m.group(1)), "end": srt_time_to_sec(m.group(2)),
                    "text": body, "_ass": True})
    return out


def overlay_ass(path: Path, width: int, height: int, duration: float, *,
                srt_text: str | None = None, subtitle_style: dict | None = None,
                text_wm: dict | None = None, extra_cues: list[dict] | None = None) -> None:
    """生成最终成片用的 ASS：外挂字幕 + 文字水印。"""
    st = subtitle_style or {}
    font = st.get("font") or "Noto Sans CJK SC"
    size = int(st.get("size") or 46)
    lines = [HEADER.format(
        w=width, h=height, font=font, size=size,
        primary=hex_to_ass(st.get("color", "#FFFFFF")),
        outline_color=hex_to_ass(st.get("outline_color", "#000000")),
        bold=-1 if st.get("bold", True) else 0,
        italic=-1 if st.get("italic") else 0,
        outline=float(st.get("outline", 2.4)), shadow=float(st.get("shadow", 0)),
        ml=int(st.get("margin_lr", 60)), mr=int(st.get("margin_lr", 60)),
        mv=int(st.get("margin_v", 56)),
    )]
    max_chars = int(st.get("max_chars") or 18)
    opacity = float(st.get("opacity", 1.0))
    tags = _style_tags(st, {}, opacity)

    cues = parse_srt(srt_text) if srt_text else []
    cues += extra_cues or []
    for cue in cues:
        start, end = float(cue["start"]), float(cue["end"])
        if end <= start:
            continue
        content = wrap_text(cue["text"], max_chars)
        if cue.get("_ass"):
            body = _escape(content)
        else:
            body = _escape(content)
        lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Default,,0,0,0,,"
                     f"{{{tags}\\an2\\pos({width // 2},{height - int(st.get('margin_v', 56))})}}{body}")

    if text_wm and text_wm.get("content"):
        x, y, an = _anchor(text_wm.get("position", "bottom-right"), width, height,
                           int(text_wm.get("margin", 24)))
        wm_style = {"font": font, "size": int(text_wm.get("size", 28)),
                    "color": text_wm.get("color", "#FFFFFF"), "outline": 1.2,
                    "outline_color": "#000000", "bold": False}
        wm_tags = _style_tags(wm_style, {}, float(text_wm.get("opacity", 0.55)))
        start = float(text_wm.get("start", 0.0) or 0.0)
        end = text_wm.get("end")
        end = duration if end is None else min(duration, float(end))
        lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Default,,0,0,0,,"
                     f"{{{wm_tags}\\an{an}\\pos({x},{y})}}{_escape(str(text_wm['content']))}")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def read_text(path: str | Path) -> str:
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise VcliError(Codes.IO, f"读取字幕失败: {path}", details=str(exc))
    for enc in ("utf-8-sig", "utf-16", "gb18030", "big5", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")

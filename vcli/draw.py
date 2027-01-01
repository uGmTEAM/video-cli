"""静态绘图（给 AI 用的图片合成器）：画布尺寸 + 背景 + 文字 / 贴图 / 矢量形状 → PNG / JPG / WebP。

与 video-cli 共用 ffmpeg、libass 与字体解析：文字和矢量形状走 ASS 渲染，贴图（带透明通道的图片）走 ffmpeg overlay。

spec（JSON）示例：
{
  "width": 1920, "height": 1080,
  "background": {"type": "gradient", "from": "#0B1020", "to": "#203050", "angle": 135},
  "layers": [
    {"type": "image", "src": "logo.png", "x": 1760, "y": 80, "width": 120, "anchor": "top-right"},
    {"type": "rect", "x": 120, "y": 760, "width": 700, "height": 3, "color": "#5A7FA8"},
    {"type": "text", "content": "仰望", "x": 120, "y": 600, "anchor": "bottom-left", "size": 220,
     "color": "#FFFFFF", "bold": true, "outline": 4, "shadow": 2}
  ]
}

图层通用字段：x / y（锚点坐标，像素）+ anchor（默认 top-left）+ opacity（0..1）+ rotate（度，顺时针为正）。
anchor ∈ top-left | top | top-right | left | center | right | bottom-left | bottom | bottom-right
（指图层的哪个点落在 x,y 上）

图层类型：
  text    content, size(默认64), color, bold(默认true), italic, font, outline(描边宽), outline_color, shadow,
          opacity, max_chars(自动折行宽度，按中文字符计，默认 22), letter_spacing(px), rotate
  image   同 sticker：src, x, y, anchor, width/height(可只给一个保持比例；都不给用原尺寸), opacity, rotate
  rect     x, y, width, height, radius(圆角), color, opacity, stroke(描边宽), stroke_color, stroke_opacity, rotate
  ellipse  x, y, width/height 或 rx/ry, color, opacity, stroke, stroke_color, stroke_opacity, rotate
  line     x1, y1, x2, y2, width(线宽), color, opacity
  arrow    同 line + head(箭头长，默认 6×线宽)
注意：贴图(image)按数组顺序依次叠加；文字与矢量形状随后统一用 ASS 渲染，所以它们总是盖在贴图之上（它们之间的先后按数组顺序）。
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path

from . import ass, util
from .errors import Codes, VcliError

ANCHORS = ("top-left", "top", "top-right", "left", "center", "right",
           "bottom-left", "bottom", "bottom-right")
_AN2ASS = {"top-left": 7, "top": 8, "top-right": 9, "left": 4, "center": 5, "right": 6,
           "bottom-left": 1, "bottom": 2, "bottom-right": 3}
_AN_ALIAS = {"middle": "center", "centre": "center", "mid": "center", "c": "center",
             "topleft": "top-left", "top_left": "top-left", "topright": "top-right",
             "bottomleft": "bottom-left", "bottomright": "bottom-right",
             "upper-left": "top-left", "upper-right": "top-right",
             "lower-left": "bottom-left", "lower-right": "bottom-right"}

EXAMPLE = {
    "width": 1920,
    "height": 1080,
    "background": {"type": "gradient", "from": "#0B1020", "to": "#1B2A4A", "angle": 135},
    "layers": [
        {"type": "ellipse", "x": 1540, "y": 300, "width": 420, "height": 420, "color": "#3A5F8A", "opacity": 0.35},
        {"type": "image", "src": "logo.png", "x": 1760, "y": 80, "width": 120, "anchor": "top-right", "opacity": 0.9},
        {"type": "rect", "x": 120, "y": 742, "width": 520, "height": 4, "color": "#7FA8D8", "opacity": 0.9},
        {"type": "text", "content": "仰望", "x": 118, "y": 712, "anchor": "bottom-left", "size": 220,
         "color": "#FFFFFF", "bold": True, "outline": 4, "outline_color": "#0B1020", "shadow": 2},
        {"type": "text", "content": "从第一双仰望星空的眼睛开始", "x": 122, "y": 790, "anchor": "top-left",
         "size": 52, "color": "#C7D3E3", "bold": False, "outline": 2, "outline_color": "#0B1020"}
    ]
}


def _anchor(name) -> str:
    s = str(name or "top-left").strip().lower().replace("_", "-").replace(" ", "-")
    s = _AN_ALIAS.get(s, s)
    if s not in ANCHORS:
        raise VcliError(Codes.BAD_INPUT, f"anchor 不支持: {name}（可选: {', '.join(ANCHORS)}）")
    return s


def _pos_for_anchor(anchor: str, x: float, y: float, w: float, h: float) -> tuple[float, float]:
    """已知图层宽高时，算它的左上角坐标，使 anchor 点落在 (x, y)。"""
    ax = anchor.split("-")[-1] if "-" in anchor else anchor
    if ax not in ("left", "center", "right"):
        ax = "center"          # 单独的 top / bottom 水平居中
    left = x - w * {"left": 0.0, "center": 0.5, "right": 1.0}[ax]
    if anchor in ("top-left", "top", "top-right"):
        top = y
    elif anchor in ("bottom-left", "bottom", "bottom-right"):
        top = y - h
    else:
        top = y - h / 2.0
    return left, top


def _num(v, default: float = 0.0) -> float:
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _hex6(color: str) -> str:
    c = str(color).strip().lstrip("#")
    if len(c) == 8:
        c = c[2:]
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in c):
        return "000000"
    return c


def _alpha(opacity: float) -> int:
    o = max(0.0, min(1.0, opacity))
    return int(round((1.0 - o) * 255))


def _fmt(v: float) -> str:
    s = f"{v:.2f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _path_rect(w: float, h: float, r: float) -> str:
    r = max(0.0, min(r, w / 2.0, h / 2.0))
    if r <= 0.01:
        return f"m 0 0 l {_fmt(w)} 0 l {_fmt(w)} {_fmt(h)} l 0 {_fmt(h)}"
    k = 0.5523 * r
    p = []
    p.append(f"m {_fmt(r)} 0")
    p.append(f"l {_fmt(w - r)} 0")
    p.append(f"b {_fmt(w - r + k)} 0 {_fmt(w)} {_fmt(r - k)} {_fmt(w)} {_fmt(r)}")
    p.append(f"l {_fmt(w)} {_fmt(h - r)}")
    p.append(f"b {_fmt(w)} {_fmt(h - r + k)} {_fmt(w - r + k)} {_fmt(h)} {_fmt(w - r)} {_fmt(h)}")
    p.append(f"l {_fmt(r)} {_fmt(h)}")
    p.append(f"b {_fmt(r - k)} {_fmt(h)} 0 {_fmt(h - r + k)} 0 {_fmt(h - r)}")
    p.append(f"l 0 {_fmt(r)}")
    p.append(f"b 0 {_fmt(r - k)} {_fmt(r - k)} 0 {_fmt(r)} 0")
    return " ".join(p)


def _path_ellipse(rx: float, ry: float) -> str:
    kx, ky = 0.5523 * rx, 0.5523 * ry
    w, h = 2 * rx, 2 * ry
    p = [f"m {_fmt(rx)} 0"]
    p.append(f"b {_fmt(rx + kx)} 0 {_fmt(w)} {_fmt(ry - ky)} {_fmt(w)} {_fmt(ry)}")
    p.append(f"b {_fmt(w)} {_fmt(ry + ky)} {_fmt(rx + kx)} {_fmt(h)} {_fmt(rx)} {_fmt(h)}")
    p.append(f"b {_fmt(rx - kx)} {_fmt(h)} 0 {_fmt(ry + ky)} 0 {_fmt(ry)}")
    p.append(f"b 0 {_fmt(ry - ky)} {_fmt(rx - kx)} 0 {_fmt(rx)} 0")
    return " ".join(p)


def _shape_tags(color: str | None, opacity: float, stroke: float = 0.0,
                stroke_color: str | None = None, stroke_opacity: float = 1.0) -> str:
    parts = ["\\an7", "\\p1", "\\shad0"]
    if color:
        parts.append(f"\\1c{ass._bgr(color)}")
        parts.append(f"\\1a&H{_alpha(opacity):02X}&")
    else:
        parts.append("\\1a&HFF&")
    if stroke and stroke > 0:
        sc = stroke_color or color or "#FFFFFF"
        parts.append(f"\\3c{ass._bgr(sc)}")
        parts.append(f"\\3a&H{_alpha(stroke_opacity):02X}&")
        parts.append(f"\\bord{_fmt(stroke)}")
    else:
        parts.append("\\bord0")
    return "".join(parts)


def _plan_ass(spec: dict, base: Path, width: int, height: int) -> str:
    """把文字 / 矢量形状图层编成 ASS 文本（单一时间点即可）。"""
    font = ass._font(spec.get("font"))
    header = ass.HEADER.format(
        w=width, h=height, font=font, size=64, primary=hex2ass("#FFFFFF"), outline_color=hex2ass("#000000"),
        bold=-1, italic=0, outline=2.0, shadow=0.0, ml=0, mr=0, mv=0,
    )
    lines = [header]
    for idx, layer in enumerate(spec.get("layers") or []):
        if not isinstance(layer, dict):
            raise VcliError(Codes.BAD_INPUT, f"layers[{idx}] 必须是对象")
        kind = str(layer.get("type") or "").lower()
        if kind not in ("text", "rect", "ellipse", "circle", "line", "arrow"):
            continue
        if kind == "text":
            content = str(layer.get("content") or "")
            if not content:
                raise VcliError(Codes.BAD_INPUT, f"layers[{idx}] 文字 content 不能为空")
            content = content.replace("\\n", "\n")
            size = _num(layer.get("size"), 64.0)
            max_chars = int(_num(layer.get("max_chars"), 22))
            wrapped = ass.wrap_text(content, max(1, max_chars))
            inline = {
                "font": layer.get("font"),
                "size": size,
                "color": layer.get("color") or "#FFFFFF",
                "outline": layer.get("outline") if layer.get("outline") is not None else 2.0,
                "outline_color": layer.get("outline_color") or "#000000",
                "shadow": layer.get("shadow") if layer.get("shadow") is not None else 0.0,
                "bold": bool(layer.get("bold", True)),
                "italic": bool(layer.get("italic", False)),
            }
            opacity = _num(layer.get("opacity"), 1.0)
            tags = ass._style_tags({}, inline, opacity)
            ls = _num(layer.get("letter_spacing"), 0.0)
            if abs(ls) > 1e-6:
                tags += f"\\fsp{_fmt(ls)}"
            an = _AN2ASS[_anchor(layer.get("anchor", "top-left"))]
            x, y = _num(layer.get("x"), 0.0), _num(layer.get("y"), 0.0)
            rot = _num(layer.get("rotate"), 0.0)
            rot_tag = f"\\frz{_fmt(rot)}" if abs(rot) > 1e-6 else ""
            lines.append(
                f"Dialogue: 0,0:00:00.00,1:00:00.00,Default,,0,0,0,,"
                f"{{\\an{an}\\pos({_fmt(x)},{_fmt(y)}){rot_tag}{tags}}}{ass._escape(wrapped)}"
            )
            continue
        if kind in ("rect", "ellipse", "circle"):
            w = _num(layer.get("width"), None if layer.get("rx") is not None or layer.get("ry") is not None else 100.0)
            h = _num(layer.get("height"), None if layer.get("rx") is not None or layer.get("ry") is not None else 100.0)
            if layer.get("rx") is not None or layer.get("ry") is not None:
                rx = _num(layer.get("rx"), _num(layer.get("ry"), 50.0))
                ry = _num(layer.get("ry"), rx)
                w, h = rx * 2, ry * 2
            if kind == "rect":
                path = _path_rect(w, h, _num(layer.get("radius"), 0.0))
            else:
                path = _path_ellipse(w / 2.0, h / 2.0)
            px, py = _pos_for_anchor(_anchor(layer.get("anchor", "top-left")),
                                     _num(layer.get("x"), 0.0), _num(layer.get("y"), 0.0), w, h)
            tags = _shape_tags(layer.get("color") or "#FFFFFF", _num(layer.get("opacity"), 1.0),
                               _num(layer.get("stroke"), 0.0), layer.get("stroke_color"),
                               _num(layer.get("stroke_opacity"), 1.0))
            rot = _num(layer.get("rotate"), 0.0)
            rot_tag = ""
            if abs(rot) > 1e-6:
                # 绕图层中心旋转：\org 设到中心（绝对坐标）
                rot_tag = f"\\org({_fmt(px + w / 2.0)},{_fmt(py + h / 2.0)})\\frz{_fmt(rot)}"
            lines.append(
                f"Dialogue: 0,0:00:00.00,1:00:00.00,Default,,0,0,0,,"
                f"{{\\an7\\pos({_fmt(px)},{_fmt(py)}){rot_tag}{tags}}}{path}"
            )
            continue
        if kind in ("line", "arrow"):
            x1, y1 = _num(layer.get("x1"), 0.0), _num(layer.get("y1"), 0.0)
            x2, y2 = _num(layer.get("x2"), 0.0), _num(layer.get("y2"), 0.0)
            lw = max(0.5, _num(layer.get("width"), 3.0))
            color = layer.get("color") or "#FFFFFF"
            opacity = _num(layer.get("opacity"), 1.0)
            tags = (_shape_tags(None, opacity, lw, color, opacity))
            lines.append(
                f"Dialogue: 0,0:00:00.00,1:00:00.00,Default,,0,0,0,,"
                f"{{\\an7\\pos(0,0){tags}}}m {_fmt(x1)} {_fmt(y1)} l {_fmt(x2)} {_fmt(y2)}"
            )
            if kind == "arrow":
                dx, dy = x2 - x1, y2 - y1
                L = math.hypot(dx, dy) or 1.0
                ux, uy = dx / L, dy / L
                head = _num(layer.get("head"), lw * 6.0)
                hw = head * 0.55
                bx, by = x2 - ux * head, y2 - uy * head
                p1 = (x2, y2)
                p2 = (bx - uy * hw, by + ux * hw)
                p3 = (bx + uy * hw, by - ux * hw)
                head_tags = _shape_tags(color, opacity)
                lines.append(
                    f"Dialogue: 0,0:00:00.00,1:00:00.00,Default,,0,0,0,,"
                    f"{{\\an7\\pos(0,0){head_tags}}}m {_fmt(p1[0])} {_fmt(p1[1])} l {_fmt(p2[0])} {_fmt(p2[1])} l {_fmt(p3[0])} {_fmt(p3[1])}"
                )
            continue
    return "\n".join(lines) + "\n"


def hex2ass(color: str) -> str:
    return util.hex_to_ass(color)


def _overlay_xy(anchor: str, x: float, y: float) -> tuple[str, str]:
    """overlay 滤镜里的 x/y 表达式（w/h 为贴图缩放/旋转后的尺寸）。"""
    ax = anchor.split("-")[-1] if "-" in anchor else anchor
    if ax not in ("left", "center", "right"):
        ax = "center"          # 单独的 top / bottom 水平居中
    xa = {"left": "0", "center": "w/2", "right": "w"}[ax]
    xs = _fmt(x) if xa == "0" else f"({_fmt(x)}-{xa})"
    if anchor in ("top-left", "top", "top-right"):
        ys = _fmt(y)
    elif anchor in ("bottom-left", "bottom", "bottom-right"):
        ys = f"({_fmt(y)}-h)"
    else:
        ys = f"({_fmt(y)}-h/2)"
    return xs, ys


def _escape_opt(v: str) -> str:
    return str(v).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _build(spec: dict, base: Path, out: Path, width: int, height: int, wd: Path) -> tuple[list[str], dict]:
    """生成 ffmpeg 参数（在 wd 下执行）。返回 (cmd, info)。"""
    ff = util.ffmpeg_bin()
    bg = spec.get("background")
    if bg is None:
        bg = {"type": "color", "color": "#000000"}
    if isinstance(bg, str):
        if bg.strip().startswith("#"):
            bg = {"type": "color", "color": bg}
        else:
            bg = {"type": "image", "src": bg}
    if not isinstance(bg, dict):
        raise VcliError(Codes.BAD_INPUT, "background 必须是对象或颜色/路径字符串")
    btype = str(bg.get("type") or "color").lower()

    args = [ff, "-y", "-hide_banner", "-loglevel", "error"]
    filters: list[str] = []
    if btype in ("color", "solid"):
        c = _hex6(bg.get("color") or "#000000")
        args += ["-f", "lavfi", "-i", f"color=c=0x{c}:s={width}x{height}:r=1:d=1"]
        filters.append("[0:v]setsar=1[b0]")
    elif btype == "gradient":
        c0, c1 = _hex6(bg.get("from") or "#000000"), _hex6(bg.get("to") or "#333333")
        ang = math.radians(_num(bg.get("angle"), 135.0))
        dx, dy = math.cos(ang), math.sin(ang)
        L = abs(width * dx) + abs(height * dy)
        cx, cy = width / 2.0, height / 2.0
        # gradients 滤镜要求坐标非负：把渐变线端点夹进画布范围
        x0 = min(max(cx - dx * L / 2.0, 0.0), float(width))
        y0 = min(max(cy - dy * L / 2.0, 0.0), float(height))
        x1 = min(max(cx + dx * L / 2.0, 0.0), float(width))
        y1 = min(max(cy + dy * L / 2.0, 0.0), float(height))
        if abs(x1 - x0) < 0.5 and abs(y1 - y0) < 0.5:
            x0, y0, x1, y1 = 0.0, 0.0, float(width), 0.0
        src = (f"gradients=s={width}x{height}:r=1:d=1:c0=0x{c0}:c1=0x{c1}"
               f":x0={x0:.1f}:y0={y0:.1f}:x1={x1:.1f}:y1={y1:.1f}")
        args += ["-f", "lavfi", "-i", src]
        filters.append("[0:v]setsar=1[b0]")
    elif btype in ("image", "photo", "picture"):
        src_p = (base / str(bg.get("src") or "")).resolve()
        if not src_p.exists():
            raise VcliError(Codes.MISSING_FILE, f"背景图不存在: {src_p}")
        args += ["-i", str(src_p)]
        fit = str(bg.get("fit") or "cover").lower()
        if fit == "contain":
            padc = _hex6(bg.get("pad_color") or "#000000")
            ch = (f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
                  f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x{padc}")
        elif fit in ("fill", "stretch"):
            ch = f"[0:v]scale={width}:{height}:flags=lanczos"
        elif fit == "none":
            ch = "[0:v]null"
        else:
            ch = (f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                  f"crop={width}:{height}")
        blur = _num(bg.get("blur"), 0.0)
        if blur > 0:
            ch += f",gblur=sigma={_fmt(blur)}"
        b = _num(bg.get("brightness"), 0.0)
        con = _num(bg.get("contrast"), 1.0)
        sat = _num(bg.get("saturation"), 1.0)
        if abs(b) > 1e-6 or abs(con - 1.0) > 1e-6 or abs(sat - 1.0) > 1e-6:
            ch += f",eq=brightness={_fmt(b)}:contrast={_fmt(con)}:saturation={_fmt(sat)}"
        ch += ",setsar=1[b0]"
        filters.append(ch)
    else:
        raise VcliError(Codes.BAD_INPUT, f"background.type 不支持: {btype}（color / gradient / image）")

    idx = 1
    cur = "b0"
    n_img = 0
    for li, layer in enumerate(spec.get("layers") or []):
        kind = str(layer.get("type") or "").lower()
        if kind not in ("image", "sticker"):
            continue
        src = base / str(layer.get("src") or "")
        if not src.exists():
            raise VcliError(Codes.MISSING_FILE, f"layers[{li}] 贴图不存在: {src}")
        args += ["-i", str(src.resolve())]
        inp = idx
        idx += 1
        chain: list[str] = []
        lw, lh = layer.get("width"), layer.get("height")
        if lw is not None and lh is not None:
            chain.append(f"scale={int(_num(lw))}:{int(_num(lh))}:flags=lanczos")
        elif lw is not None:
            chain.append(f"scale={int(_num(lw))}:-1:flags=lanczos")
        elif lh is not None:
            chain.append(f"scale=-1:{int(_num(lh))}:flags=lanczos")
        chain.append("format=rgba")
        op = _num(layer.get("opacity"), 1.0)
        if op < 0.999:
            chain.append(f"colorchannelmixer=aa={_fmt(max(0.0, op))}")
        rot = _num(layer.get("rotate"), 0.0)
        if abs(rot) > 1e-6:
            rad = rot * math.pi / 180.0
            chain.append(f"rotate=a={rad:.6f}:ow=rotw({rad:.6f}):oh=roth({rad:.6f}):c=none")
        label = f"st{n_img}"
        filters.append(f"[{inp}:v]{','.join(chain)}[{label}]")
        x, y = _num(layer.get("x"), 0.0), _num(layer.get("y"), 0.0)
        ox, oy = _overlay_xy(_anchor(layer.get("anchor", "top-left")), x, y)
        nxt = f"v{n_img}"
        filters.append(f"[{cur}][{label}]overlay=x='{ox}':y='{oy}':format=auto[{nxt}]")
        cur = nxt
        n_img += 1

    # 文字 + 矢量形状（ASS）
    has_ass = any(str(l.get("type") or "").lower() in ("text", "rect", "ellipse", "circle", "line", "arrow")
                  for l in (spec.get("layers") or []) if isinstance(l, dict))
    if has_ass:
        ass_path = wd / "draw.ass"
        ass_path.write_text(_plan_ass(spec, base, width, height), encoding="utf-8")
        sub = f"subtitles=filename='draw.ass'"
        fdir = spec.get("font_dir")
        if fdir:
            sub += f":fontsdir='{_escape_opt(str(fdir))}'"
        filters.append(f"[{cur}]{sub}[vout]")
        cur = "vout"
    cmd = args + ["-filter_complex", ";".join(filters), "-map", f"[{cur}]", "-frames:v", "1"]
    ext = out.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        cmd += ["-q:v", "1"]
    elif ext == ".webp":
        cmd += ["-quality", "92"]
    cmd += [str(out)]
    return cmd, {"has_ass": has_ass, "images": n_img}


def draw(spec: dict, base: Path, out: Path | None = None, width: int | None = None,
         height: int | None = None, dry_run: bool = False) -> dict:
    """按 spec 渲染一张静态图。"""
    if not isinstance(spec, dict):
        raise VcliError(Codes.BAD_INPUT, "draw spec 顶层必须是 JSON 对象")
    w = int(width if width is not None else _num(spec.get("width", spec.get("w")), 1920))
    h = int(height if height is not None else _num(spec.get("height", spec.get("h")), 1080))
    if w <= 0 or h <= 0 or w > 16384 or h > 16384:
        raise VcliError(Codes.BAD_INPUT, f"画布尺寸不合法: {w}x{h}（1..16384）")
    layers = spec.get("layers")
    if layers is None:
        layers = []
    if not isinstance(layers, list):
        raise VcliError(Codes.BAD_INPUT, "layers 必须是数组")
    allowed = ("text", "image", "sticker", "rect", "ellipse", "circle", "line", "arrow")
    for i, l in enumerate(layers):
        if not isinstance(l, dict):
            raise VcliError(Codes.BAD_INPUT, f"layers[{i}] 必须是对象")
        t = str(l.get("type") or "").lower()
        if t not in allowed:
            raise VcliError(Codes.BAD_INPUT, f"layers[{i}].type 不支持: {t}（可选: {', '.join(allowed)}）")

    if out is None:
        name = str(spec.get("output") or "draw.png")
        out_path = Path(name).expanduser()
        if not out_path.is_absolute():
            out_path = (base / out_path).resolve()
    else:
        out_path = Path(out).expanduser()
        if not out_path.is_absolute():
            out_path = out_path.resolve()
        if out_path.is_dir():
            out_path = out_path / (Path(str(spec.get("output") or "draw.png")).name)
    ext = out_path.suffix.lower()
    if ext == "":
        out_path = out_path.with_suffix(".png")
        ext = ".png"
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        raise VcliError(Codes.BAD_INPUT, f"输出格式不支持: {ext}（png / jpg / webp）")
    util.ensure_parent(out_path)

    wd = Path(tempfile.mkdtemp(prefix="vcli-draw-"))
    try:
        cmd, info = _build(spec, base, out_path, w, h, wd)
        res = {"ok": True, "output": str(out_path), "width": w, "height": h,
               "layers": len(layers), "images": info["images"], "ass": info["has_ass"],
               "cmd": cmd}
        if dry_run:
            res["dry_run"] = True
            return res
        util.run_cmd(cmd, cwd=wd, timeout=300, what="ffmpeg 绘图")
        res["size"] = out_path.stat().st_size if out_path.exists() else 0
        return res
    finally:
        try:
            import shutil
            shutil.rmtree(wd, ignore_errors=True)
        except OSError:
            pass


def draw_file(path: str, out: str | None = None, width: int | None = None,
              height: int | None = None, dry_run: bool = False) -> dict:
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise VcliError(Codes.MISSING_FILE, f"spec 文件不存在: {p}")
    try:
        spec = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise VcliError(Codes.BAD_INPUT, f"JSON 解析失败: {exc}",
                        details={"line": exc.lineno, "col": exc.colno})
    return draw(spec, p.parent, Path(out) if out else None, width, height, dry_run)


def example() -> dict:
    return {"ok": True, "example": True, "spec": EXAMPLE}

"""场景级运动：关键帧 + 缓动 + 表达式（纯函数，可单测）。

关键帧写法（scene.keyframes）：
    [
      {"t": 0.0, "zoom": 1.0, "x": 0.5, "y": 0.5, "rotate": 0, "opacity": 1, "ease": "in_out"},
      {"t": 2.0, "zoom": 1.25, "x": 0.35, "y": 0.45}
    ]

- t：相对本幕起点的秒数；省略 t 的按出现顺序均分到 [0, duration]
- 缺首（t>0）/缺尾（t<duration）自动补首尾值
- 缺某属性时沿用前一个关键帧的值（首个缺省用 defaults）
- ease：linear | in | out | in_out（二次）；expo_in | expo_out | expo_in_out；
        back_in | back_out | back_in_out；bounce_in | bounce_out | bounce_in_out
        （ease 属于该关键帧到下一关键帧的这一段）
- x / y：0..1 的取景窗口位置（0.5 居中，0 最左/上，1 最右/下），默认 0.5
- zoom 中心：scene.zoom_center = [cx, cy]（0..1）→ 作为 x/y 的缺省值
- 表达式模式：scene.zoom_expr / x_expr / y_expr（字符串，可用 t = 秒、on = 帧）
"""
from __future__ import annotations

import math
import re

PROPS = ("zoom", "x", "y", "rotate", "opacity")
DEFAULTS = {"zoom": 1.0, "x": 0.5, "y": 0.5, "rotate": 0.0, "opacity": 1.0}

EASES = (
    "linear", "in", "out", "in_out",
    "expo_in", "expo_out", "expo_in_out",
    "back_in", "back_out", "back_in_out",
    "bounce_in", "bounce_out", "bounce_in_out",
)
EASE_ALIAS = {"ease-in": "in", "ease-out": "out", "ease-in-out": "in_out",
              "ease": "in_out", "expo": "expo_out", "back": "back_out",
              "bounce": "bounce_out"}


def _sq(x: str) -> str:
    return f"({x})*({x})"


def _bounce_out(p: str) -> str:
    t = f"({p})"
    return (f"if(lt({t},0.363636),7.5625*{_sq(t)},"
            f"if(lt({t},0.727273),7.5625*{_sq(f'({t}-0.545455)')}+0.75,"
            f"if(lt({t},0.909091),7.5625*{_sq(f'({t}-0.818182)')}+0.9375,"
            f"7.5625*{_sq(f'({t}-0.954545)')}+0.984375)))")


def ease_expr(name: str, p: str) -> str:
    """返回 p∈[0,1] → 缓动值的 ffmpeg 表达式。"""
    name = EASE_ALIAS.get(str(name).lower(), str(name).lower())
    t = f"({p})"
    if name == "linear":
        return t
    if name == "in":
        return _sq(t)
    if name == "out":
        o = f"(1-{t})"
        return f"(1-{_sq(o)})"
    if name == "in_out":
        return f"if(lt({t},0.5),2*{_sq(t)},1-2*{_sq(f'(1-{t})')})"
    if name == "expo_in":
        return f"if(eq({t},0),0,pow(2,10*{t}-10))"
    if name == "expo_out":
        return f"if(eq({t},1),1,1-pow(2,-10*{t}))"
    if name == "expo_in_out":
        return (f"if(lt({t},0.5),if(eq({t},0),0,pow(2,20*{t}-10)/2),"
                f"if(eq({t},1),1,(2-pow(2,-20*{t}+10))/2))")
    if name == "back_in":
        return f"(2.70158*{_sq(t)}*{t}-1.70158*{_sq(t)})"
    if name == "back_out":
        u = f"({t}-1)"
        return f"(1+2.70158*{_sq(u)}*{u}+1.70158*{_sq(u)})"
    if name == "back_in_out":
        c2 = 1.525
        return (f"if(lt({t},0.5),{_sq(f'(2*{t})')}*(({c2}+1)*2*{t}-{c2})/2,"
                f"({_sq(f'(2*{t}-2)')}*(({c2}+1)*(2*{t}-2)+{c2})+2)/2)")
    if name == "bounce_out":
        return _bounce_out(t)
    if name == "bounce_in":
        return f"(1-{_bounce_out(f'(1-{t})')})"
    if name == "bounce_in_out":
        return (f"if(lt({t},0.5),(1-{_bounce_out(f'(1-2*{t})')})/2,"
                f"(1+{_bounce_out(f'(2*{t}-1)')})/2)")
    return t


def has_motion(scene: dict) -> bool:
    """场景是否带了任何「运动」配置（关键帧 / 表达式 / 节拍特效）。"""
    fx = scene.get("beat_fx") or {}
    return bool(scene.get("keyframes") or scene.get("zoom_expr") or scene.get("x_expr")
                or scene.get("y_expr") or scene.get("rotate_expr") or fx.get("breathe")
                or fx.get("shake") or fx.get("glitch"))


def normalize_keyframes(raw, dur: float, defaults: dict | None = None) -> list[dict]:
    """规范化关键帧：补 t、补属性、补首尾，按时间排序。"""
    if not raw:
        return []
    base = {**DEFAULTS, **(defaults or {})}
    kfs = [{**k} for k in raw]
    n = len(kfs)
    if n == 1:
        k = kfs[0]
        k["t"] = 0.0
        out = [dict(k)]
        out.append({**k, "t": float(dur)})
        kfs = out
    else:
        for i, k in enumerate(kfs):
            if k.get("t") is None:
                k["t"] = float(dur) * i / (n - 1)
    kfs.sort(key=lambda k: float(k["t"]))
    last = dict(base)
    for k in kfs:
        for p in PROPS:
            if k.get(p) is not None:
                last[p] = float(k[p])
            else:
                k[p] = last[p]
        k["t"] = float(k["t"])
        if k.get("ease") is None:
            k["ease"] = "in_out"
    if kfs[0]["t"] > 1e-6:
        kfs.insert(0, {**kfs[0], "t": 0.0})
    if kfs[-1]["t"] < float(dur) - 1e-6:
        kfs.append({**kfs[-1], "t": float(dur)})
    return kfs


def piecewise_expr(kfs: list[dict], prop: str, var: str) -> str:
    """把关键帧序列编译成分段 ffmpeg 表达式（var 为时间表达式，单位秒）。"""
    vals = [(float(k["t"]), float(k[prop]), k.get("ease") or "in_out") for k in kfs]
    if len(vals) == 1:
        return f"{vals[0][1]:.6f}"
    expr = f"{vals[-1][1]:.6f}"
    for i in range(len(vals) - 2, -1, -1):
        t0, v0, e0 = vals[i]
        t1, v1, _ = vals[i + 1]
        span = max(1e-6, t1 - t0)
        p = f"(({var}-{t0:.4f})/{span:.4f})"
        e = ease_expr(e0, p)
        seg = f"({v0:.6f}+({v1 - v0:.6f})*({e}))"
        expr = f"if(lt({var},{t1:.4f}),{seg},{expr})"
    return expr


def _sub_t(expr: str, fps: int) -> str:
    """把用户表达式里的 t 换成 on/fps（zoompan 的 z/x/y 用帧计数）。"""
    return re.sub(r"(?<![A-Za-z0-9_])t(?![A-Za-z0-9_])", f"(on/{fps})", str(expr))


def build(scene: dict, dur: float, fps: int, zoom_default: float = 1.15) -> dict:
    """生成 apply_motion 需要的表达式。返回 None 表示该字段用 kenburns 原值。"""
    out: dict = {}
    kfs = normalize_keyframes(scene.get("keyframes"), dur, defaults={
        "zoom": zoom_default,
        "x": (scene.get("zoom_center") or [0.5, 0.5])[0],
        "y": (scene.get("zoom_center") or [0.5, 0.5])[1],
        "rotate": 0.0,
        "opacity": 1.0,
    })
    var = f"(on/{fps})"
    if kfs:
        out["kfs"] = kfs
        for prop in ("zoom", "x", "y"):
            out[prop] = piecewise_expr(kfs, prop, var)
        # rotate 滤镜用 t（秒），不是 on
        out["rotate"] = piecewise_expr(kfs, "rotate", "t")
    for prop, key in (("zoom", "zoom_expr"), ("x", "x_expr"), ("y", "y_expr")):
        if scene.get(key):
            out[prop] = str(scene[key])
            # 表达式模式允许写 t（秒）或 on（帧）
            out[prop] = _sub_t(out[prop], fps)
    return out

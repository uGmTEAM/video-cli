# video-cli

面向 AI 的 Linux 命令行视频制作工具。**不需要手写 ffmpeg 滤镜**：AI 只写一份 `job.json`，一条命令产出成片；所有命令支持 `--json`，返回结构化结果与错误码。

- 运行形态：容器（Docker，推荐）、任意 Linux，或 **Windows 原生**（不依赖 Docker，见下文「不依赖 Docker 运行」）
- 依赖策略：`scripts/fetch_deps.sh` 把 ffmpeg 静态二进制、中文字体、yt-dlp 收进 `vendor/`，之后安装与容器构建不再下载大文件
- 所有视频处理由 ffmpeg 完成，字幕/标题由 ASS(libass) 渲染，不依赖 Pillow/ImageMagick

## 能力

| 类别 | 支持 |
| --- | --- |
| 素材 | 图片、视频、纯色、渐变 |
| 动效 | Ken Burns（推近/拉远/左右上下平移）、淡入淡出、滑动、转场 46 种 |
| 文字 | 标题动画（fade / fade_up / slide / typewriter）、任意坐标、字体/字号/描边/透明度 |
| 字幕 | SRT / ASS 烧录、自动折行、位置与样式配置 |
| 音频 | BGM 循环、场景配音、音量(dB)、淡入淡出、闪避 ducking、loudnorm 归一化 |
| 水印 | 图片水印（位置/宽度/透明度/时间段）、文字水印 |
| 规格 | 1080p/720p/4K/竖屏/方屏、任意 `宽x高`、fps、CRF |
| 工具 | probe、抽帧、封面（可带标题）、GIF、yt-dlp 下载、TTS/ASR 接口 |

## 不依赖 Docker 运行（Windows 原生）

video-cli 本身只是 Python + ffmpeg，不绑定 Docker。Windows 上原生跑只需两样东西：

1. **一份带 libass 的完整 ffmpeg / ffprobe**。本仓库自带便携版：`vendor/ffmpeg-win64/bin/{ffmpeg,ffprobe}.exe`
   （gyan.dev essentials build，含 libx264/libx265/aac、subtitles/zoompan/xfade/loudnorm/gradients、gdigrab/dshow）。
   `util.ffmpeg_bin()` 会依次找：环境变量 `VCLI_FFMPEG` → 仓库内置 `vendor/ffmpeg-win64/bin/ffmpeg.exe` → PATH → `ffmpeg`；ffprobe 同理。
   换机器/换位置时只要带上 `vendor/ffmpeg-win64` 整个目录（或设置 `VCLI_FFMPEG` / `VCLI_FFPROBE`）。
2. **Python 3.10+**（CI 用 3.12；video-cli 无第三方 Python 依赖）。

可选：中文字体用系统自带的「Microsoft YaHei」（Windows 上默认字体自动从 `Noto Sans CJK SC` 换成它，无需安装 Noto）；
下载用 `yt-dlp`（`pip install yt-dlp` 或 `python -m yt_dlp` 均可）；B 站专用 bilic 只有 Linux 二进制，原生 Windows 走 yt-dlp。

```powershell
# 在仓库根目录（或任何目录，只要 PYTHONPATH 指到仓库根）
cd G:\everyagent\video-cli
.\bin\video.cmd doctor --json                 # 期望 ok: true，filters/encoders 全绿，fonts.count > 0
.\bin\video.cmd render job.json --json         # 和容器里完全同一套代码 / 同一份 job
.\bin\video.cmd analyze bgm.mp3 --json
.\bin\video.cmd plan bgm.mp3 --images .\pics --count 8 --out job.json
.\bin\video.cmd record --mode screen --duration 10 --audio mic --out rec.mp4   # 自带 ffmpeg 有 gdigrab + dshow
# 或不用 wrapper： python -m vcli render job.json --json  （cwd = 仓库根，或先 set PYTHONPATH=G:\everyagent\video-cli）
```

说明：
- `bin\video.cmd` 只是设置 `PYTHONPATH` 后调 `python -m vcli %*`；`bin/video`（bash）是 Linux/容器入口
- `record`（录屏/录音）**本来就只能本机跑**（需要桌面 + dshow/gdigrab）；现在原生 ffmpeg 同样带这些设备，不用再借剪映/Trae 的 ffmpeg
- 分析缓存 `.vcli-audio-cache.json` 会写在 job 所在目录（原生与容器共用同一逻辑）
- Windows 下 job 里引用素材的路径建议用 `/`（或相对路径由 spec 统一解析）；容器里访问 Windows 路径需挂载卷，原生则不需要

## 快速开始（Docker）

```bash
cd video-cli

# 方式 A：联网构建（apt 装 ffmpeg + 中文字体）
docker build -t video-cli .

# 国内网络建议加镜像参数（实测可用）
docker build --build-arg APT_MIRROR=mirrors.aliyun.com -t video-cli .

# 方式 B：离线依赖（先在有网机器上执行一次，把 vendor/ 一起拷走）
bash scripts/fetch_deps.sh
docker build -t video-cli .

mkdir -p work && cd work
docker run --rm -v "$PWD:/work" video-cli demo --out demo.mp4 --json
```

`/work` 是工作目录，`job.json`、素材、输出都放这里。容器内命令就是 `video`：

```bash
docker run --rm -v "$PWD:/work" video-cli render job.json --json
docker run --rm -v "$PWD:/work" video-cli doctor --json
```

## 本机安装（Linux）

```bash
bash scripts/fetch_deps.sh        # 可选：准备离线依赖
bash scripts/install.sh           # 装到 ~/.local/bin，字体装到 ~/.local/share/fonts
export PATH="$HOME/.local/bin:$PATH"
video doctor --json
```

## 命令

```bash
video render job.json [--out out.mp4] [--dry-run] [--keep-work] [--json]
video probe media.mp4 [--json]
video fonts [--dir ./fonts] [--json]
video frames media.mp4 --at 1,5.5,00:01:10 --out frames/ [--json]
video cover media.mp4 --at 1 --title "标题" --subtitle "副标题" [--width 1080] [--dim 0.25] [--json]
video gif media.mp4 --start 0 --end 3 --fps 12 --width 480 [--json]
video download URL --out downloads/ --quality 1080 [--audio-only] [--json]
video tts "要念的文字" --out voice.mp3 [--voice zh-CN-x] [--json]
video asr voice.mp3 --out subs.srt [--language zh] [--json]
video analyze bgm.mp3 [--scenes 12] [--min-gap 0.34] [--quantile 0.62] [--json]  # 精确 BPM/DP 拍点/重音/段落
video audio clip.mp4 [--out bgm.wav] [--sr 44100] [--channels 2] [--json]       # 抽音轨（wav/mp3/m4a）
video beat bgm.mp3 [--scenes 12] [--threshold-db -35] [--json]   # BPM / 起音点 / N 幕建议时长
video snap job.json [--out job2.json] [--recompute] [--json]      # bars/snap 卡点写回 job
video plan bgm.mp3 --images ./pics --count 8 --out job.json [--bars 2] [--fx] [--no-pulse]  # 音频+图库→job
video draw spec.json [--out cover.png] [--width 1280] [--height 720] [--dry-run] [--example]  # 静态绘图（海报/封面/合成图）
video devices [--json]                                           # 列出采集设备并自动分类
video record --mode screen --duration 10 --audio mic [--out rec.mp4] [--dry-run]
video record --mode window --title "记事本" --duration 10 --audio none
video record --mode region --region 100,100,640,360 --duration 10 --audio both --at 14:30
video record --mode audio --duration 30 --audio mic --out voice.wav
video select ./assets --count 8 --duration 30 --aspect 16:9 [--out scenes.json] [--json]
video autocrop clip.mp4 --width 1080 --height 1920 [--json]      # 需 ultralytics
video extensions [--json]                                        # 10 个扩展模块及可用状态
video demo --out demo.mp4 [--json]
video init ./my-project [--json]
video doctor [--json]
video schema
```

- 退出码：`0` 成功，`1` 失败（带错误码），`2` 参数用法错误
- 所有子命令都支持 `--json` 与 `--verbose`
- `--json` 时 stdout 只有一行 JSON；进度事件以 NDJSON 写到 stderr：`{"event":"progress","phase":"scene[1]/3","percent":42.0,...}`
- 失败结构：`{"ok":false,"error":{"code":"E2001","message":"...","hint":"...","details":...}}`
- `--dry-run` 返回将执行的 ffmpeg 命令与时间轴，便于 AI 预检查

## job.json

最小可用：

```json
{
  "project": "hello",
  "output": "out/hello.mp4",
  "video": {"preset": "1080p", "fps": 30},
  "scenes": [
    {"type": "gradient", "gradient": {"from": "#0F172A", "to": "#1D4ED8"},
     "duration": 4,
     "texts": [{"content": "Hello", "pos": "center", "anim": "fade_up", "size": 96}]}
  ]
}
```

完整规范见 `schema/job.schema.json`（`video schema` 可直接打印），更多示例在 `examples/`。

### 顶层

| 字段 | 说明 |
| --- | --- |
| `project` | 项目名，缺省输出为 `out/<project>.mp4` |
| `output` | 成片路径，相对 job.json 所在目录 |
| `font_dir` | 自定义字体目录（传给 libass） |
| `video` | `preset` / `size` / `fps` / `crf` / `encoder` / `encode_preset` / `pix_fmt` / `audio_bitrate` / `faststart` |
| `audio` | `normalize`、`loudness`、`silent_track`、`bgm` |
| `subtitles` | `src`(SRT) 或 `ass`、`style`、`font_dir`、`burn`（默认 true；false 则不烧录，mp4/mov 软封装 `mov_text`、mkv 为 `srt`） |
| `watermark` | 图片水印：`image`、`position`、`width`、`opacity`、`margin`、`start`、`end` |
| `text_watermark` | 文字水印：`content`、`position`、`size`、`color`、`opacity` |
| `scenes` | 场景数组，至少 1 个 |

`preset` 可选：`1080p` `720p` `480p` `4k` `vertical_1080` `vertical_720` `vertical_480` `square_1080` `square_720`；或用 `size: "1920x1080"`。

`video` 的编码字段现在全部生效：`encoder` / `pix_fmt` / `audio_bitrate` / `faststart` 未指定时按输出后缀取默认（mp4/mkv/mov: libx264 + yuv420p + aac 192k + `+faststart`；webm: libvpx-vp9 + libopus；gif/webp/apng 固定编码器），显式指定则覆盖。`encoder` 支持 `libx264` `libx265` `libvpx-vp9` `libaom-av1` `libsvtav1`（质量参数按编码器自动选 preset+crf 或 `-b:v 0`+crf）。

`bgm` 可写字符串路径，或对象：

```json
{"src": "assets/bgm.mp3", "volume_db": -16, "fade_in": 1, "fade_out": 2,
 "loop": true, "ducking": true, "duck_threshold": 0.03, "duck_ratio": 8}
```

`ducking` 在有配音时自动压低 BGM（sidechaincompress）。

### 场景

| 字段 | 说明 |
| --- | --- |
| `type` | `image` / `video` / `color` / `gradient` |
| `src` | 图片或视频路径（相对 job.json） |
| `duration` | 成片时长；图片/纯色/渐变必填；视频可截断 |
| `color` / `gradient` | 纯色 `#RRGGBB`；渐变 `{"from":"#000","to":"#333"}` |
| `fit` | `cover`（裁切铺满）/ `contain`（黑边）/ `blur`（模糊背景） |
| `kenburns` | `{"mode":"in|out|left|right|up|down","zoom":1.18}`，仅图片有效 |
| `transition` | 与**上一场景**之间的转场：`{"type":"fade","duration":0.6}` |
| `texts` | 文字数组，时间相对场景起点 |
| `pulse` | 缩放脉动（跟随重音），见下文 |
| `_timeline_skip` | 本幕不画顶栏时间轴（如黑场、纯色过渡） |
| `audios` | 场景音频数组（配音），时间相对场景起点 |
| `start_time` | 视频素材起始偏移（秒） |
| `speed` / `reverse` / `rotate` | 变速 / 倒放 / 旋转 0/90/180/270 |

`texts` 元素：

```json
{"content": "标题\n换行", "start": 0, "end": 3, "pos": "center",
 "anim": "fade_up", "size": 88, "color": "#FFFFFF", "font": "Noto Sans CJK SC",
 "outline": 2, "outline_color": "#000000", "opacity": 1, "max_chars": 22}
```

- `pos`：`center` `top` `bottom` `top-left` `top-right` `bottom-left` `bottom-right` `center-left` `center-right`，或 `[x, y]`
- `anim`：`none` `fade` `fade_up` `fade_down` `slide_left` `slide_right` `typewriter` `char_fade`
- `char_fade`（逐字快速淡入）：每个字独立 `\alpha` + `\t` 淡入；`char_gap`（相邻字开始淡入的间隔，毫秒，默认 45；设 `0` 则整行同时出现）、`char_fade_dur`（单字淡入时长，毫秒，默认 90）；`fade_out_at`（相对本条文字起点的淡出起点，秒，不设则不淡出）、`fade_out_dur`（毫秒，默认 300）。多行文本退回普通 fade。
- 中文换行按显示宽度自动折行；`\n` 强制换行

### 缩放脉动 `pulse`

场景级字段，叠在 `kenburns` 基准上；每个重音一条指数回落曲线，落回基准缩放：

```json
"pulse": {"hits": [[0.5, 0.012], [1.3, 0.028], [2.1, 0.04]], "cap": 0.04, "decay": 3.2}
```

| 字段 | 说明 |
| --- | --- |
| `hits` | `[[相对本幕秒数, 该下幅度], ...]`，逐下按强度给幅度（最多取 48 个） |
| `times` | `[秒, ...]`，统一下调 `amp`（无 `hits` 时用） |
| `amp` | 每下叠到 zoom 上的量，默认 0.04 |
| `cap` | `hits` 多家叠加后的封顶值 |
| `decay` | 指数回落速率，默认 3.5 |
| `period` | 固定周期退路的拍长（秒），默认 0.4697 |

`kenburns.zoom` 是静息缩放（例如 1.02），`pulse` 在它之上加；`mode` 为 `none` 但给了 `pulse` 时自动按 `in` + zoom≥1.02 处理。

### 顶栏时间轴 `text_style.timeline`

顶层 `text_style` 除了全局样式（font/size/color/outline/…）外，可开启一条随全片推进的进度时间轴：

```json
"text_style": {"timeline": {"x0": 230, "y": 58, "w": 1460, "height": 3,
                            "label_size": 22, "track_color": "#8DA0B8",
                            "progress_color": "#E9F0F9", "tick_color": "#FFFFFF"}}
```

- 底轨 + 进度条（`\fscx` 从本幕起点比例拉到终点比例）+ 移动播放头
- 左侧年份标签取自本幕 `texts` 里第一个 4 位年份（或“未来”）
- 场景设 `"_timeline_skip": true` 可跳过（黑场、纯色过渡用）
- 进度依赖 `render.plan()` 注入的 `_start` / `_total`；单独调用 `scene_text_ass` 不会画时间轴

### 时间轴

- 转场会让后一段提前开始，工具自动计算每段起点与总时长
- 场景 `audios` 的 `start` 会叠加场景起点，与画面自动对齐
- 转场时长超过相邻片段 80% 时自动缩短并告警

## 语音接口协议（可选）

工具不内置模型，只调用 HTTP 服务，方便接 Kokoro、GPT-SoVITS、FunASR、Whisper 等。

TTS：`VCLI_TTS_URL`，POST JSON

```json
{"text": "...", "voice": "default", "speed": 1.0, "format": "mp3"}
```

响应可以是 `audio/*` 二进制，或 `{"audio_base64": "..."}` / `{"url": "..."}`。

ASR：`VCLI_ASR_URL`，POST JSON

```json
{"audio_base64": "...", "language": "auto", "format": "srt", "filename": "voice.mp3"}
```

响应 `{"srt": "..."}` 或 `{"segments": [{"start": 0.5, "end": 2.1, "text": "..."}]}`。

鉴权：`VCLI_TTS_TOKEN` / `VCLI_ASR_TOKEN`（Bearer）。也可用 `--url` / `--token` 按次指定。

## 动画：关键帧 / 表达式 / 节拍特效 / 文字 / 扩散圆

### 关键帧（场景级）

```json
"keyframes": [
  {"t": 0.0, "zoom": 1.0, "x": 0.5, "y": 0.5, "rotate": 0, "opacity": 0, "ease": "in_out"},
  {"t": 2.0, "zoom": 1.25, "x": 0.35, "y": 0.45, "rotate": 3}
]
```

- 属性：`zoom`、`x`/`y`（0..1 取景窗口位置，0.5 居中）、`rotate`（度）、`opacity`（0..1）
- `t` 秒（相对本幕起点）；省略 `t` 的按出现顺序均分；缺首尾自动补首尾值；缺属性沿用前值
- `ease`：`linear` `in` `out` `in_out`；`expo_*`；`back_*`；`bounce_*`（`*` = in/out/in_out）
- 缩放中心：`zoom_center: [cx, cy]`（0..1）→ 作为 x/y 缺省
- 表达式模式：`zoom_expr` / `x_expr` / `y_expr` / `rotate_expr`（字符串，`t` 秒、`on` 帧）
- `opacity` 目前实现为淡黑（0→1 / 1→0 两段 fade），满屏素材等价于透明度

### 节拍特效 `beat_fx`（hits/times 缺省回落到本幕 `pulse` 的）

```json
"beat_fx": {"breathe": {"amp": 0.01, "period": 3},
            "shake": {"amp": 8, "decay": 10, "freq": 22},
            "glitch": {"amp": 22, "dur": 0.07},
            "flash": {"color": "#FFFFFF", "opacity": 0.35, "dur": 0.12}}
```

- `breathe` 低频正弦缩放；`shake` 重音抖动（x/y 位移）；`glitch` 硬跳位错；`flash` ASS 白幕淡出
- 每个特效都可自带 `hits: [[t, 0..1], ...]` 或 `times: [t, ...]`

### 文字动画（`texts[].anim` 新增）

`bounce`（逐字弹入，`char_gap`/`char_anim_dur`/`overshoot`）、`rise`（逐字上浮，`rise_px`）、
`karaoke`（逐字变色，`karaoke_from` 未唱色、`karaoke_dur` 扫过时长）、`blur`（整行模糊入场，`blur_radius`）。
`bounce`/`rise` 用估算字宽逐字定位，多行文本回退普通淡入。

### 扩散圆 `ripple`

从坐标点持续生成向外扩散、逐渐变淡的圆环/实心圆（ASS 矢量绘制，`\p1` + `\fscx/\fscy` 缩放 + `\3a/\1a` 渐隐）：

```json
"ripple": {"x": 960, "y": 540, "origins": [[960, 540], [400, 300]],
           "interval": 0.8, "layers": 2, "layer_gap": 0.15,
           "start_radius": 10, "max_radius": 360, "life": 1.5, "opacity": 0.7,
           "color": "#FFFFFF", "width": 3, "fill": false, "glow": 4, "ease": "out"}
```

- 触发：`interval`（每个 origin 都生成）/ `times` / `hits`（按顺序轮换 origin）/ 都缺省用 `pulse` 的 hits/times
- `layers` 同心多层（各层延迟 `layer_gap`），`fill` 实心圆，`glow` 柔化光晕，`ease` = ASS `\t` accel（in/out/linear）
- 注意：ASS 叠加是普通 alpha 合成（没有屏幕混合）；白色圆环在暗背景上观感接近 screen

## 自动卡点：`bars` / `snap`

每幕可写 `bars`（小节数）或 `snap`（吸附拍点/重音/小节），渲染时自动算出 `duration`（**不写回 job**）；用 `video snap job.json` 或 `render --write-job` 可把结果写回。

```json
{"duration": 0, "bars": 2}                               // duration = 2 小节（beats_per_bar 默认 4）
{"duration": 2.3, "snap": "beat", "snap_end": true}      // 起点吸到拍、终点也吸到拍
{"duration": 2.3, "snap": {"start": "accent", "end": "bar"}}
```

- `snap`：`beat` / `accent` / `bar`；`snap_window` 吸附窗口（默认 0.12s，scene → audio）
- `beats_per_bar`：小节拍数（默认 4，scene → audio）
- 幕起点吸附通过调整**上一幕的 duration** 实现；场景按顺序排列
- BPM/拍点来源（优先级）：`audio.analysis`（内嵌）→ `audio.analysis_path`（JSON 文件）→ `audio.bpm` + `audio.offset` → 对 `audio.bgm.src` 现场分析
- 现场分析结果缓存在 job 目录 `.vcli-audio-cache.json`（key = 音频路径|大小|mtime）；`--recompute` 忽略缓存
- 缺 `duration` 但写了 `bars`/`snap` 的场景通过校验（`video snap` 之后会带上具体 duration）

### `video plan`：音频 + 图片库 → job.json

```bash
video plan bgm.wav --images ./pics --count 8 --out job.json
video plan bgm.wav --images a.jpg b.jpg --bars 2 --fx --preset 1080p --out job.json
```

- 分幕：给 `--count` 时按拍点均分成 N 段（切点吸到拍上）；给 `--bars` 时每幕按小节数切
- 图片：目录按文件名排序（或直接给文件列表）；不够时 `--allow-repeat` 循环，否则报错
- 文字：默认从文件名提取（`001_1543_星空.jpg` → 年份 1543 + 标题 星空；无年份则整名做标题），`--no-auto-text` 关闭
- 自动 `pulse`（每幕取本幕重音 → hits，`--no-pulse` 关）；`--fx` 再加 breathe + ripple
- 音频分析结果内嵌到 `audio.analysis`，并作为 `audio.bgm`；`--duration` 可截取前 N 秒

## 静态绘图 \`video draw\`（AI 海报 / 封面 / 合成图）

和 video-cli 绑定的图片合成器：一份 JSON（draw spec）→ 一张任意尺寸的 PNG / JPG / WebP。文字与矢量形状走同一套 libass（描边/阴影/中文换行/字体回退和视频完全一致），贴图走 ffmpeg overlay。

\`\`\`bash
video draw spec.json                         # 输出 spec.output 或 draw.png
video draw spec.json --out cover.jpg         # 按后缀决定 PNG/JPG/WebP
video draw spec.json --out cover.png --width 1280 --height 720   # 临时改画布尺寸（图层坐标不缩放）
video draw --example                         # 打印一份示例 spec
video draw spec.json --dry-run --json        # 只看 ffmpeg 命令
\`\`\`

\`\`\`json
{
  "width": 1920, "height": 1080,
  "background": {"type": "gradient", "from": "#0B1020", "to": "#1B2A4A", "angle": 135},
  "layers": [
    {"type": "image",  "src": "logo.png", "x": 1760, "y": 80, "width": 120, "anchor": "top-right"},
    {"type": "rect",   "x": 120, "y": 742, "width": 520, "height": 4, "color": "#7FA8D8"},
    {"type": "text",   "content": "仰望", "x": 118, "y": 712, "anchor": "bottom-left", "size": 220,
                       "color": "#FFFFFF", "bold": true, "outline": 4, "shadow": 2}
  ]
}
\`\`\`

- **画布**：\`width\` / \`height\` 任意像素（\`--width/--height\` 可临时覆盖）；输出后缀 \`.png\` / \`.jpg\` / \`.webp\`
- **背景** \`background\`：\`{"type":"color","color":"#..."}\`、\`{"type":"gradient","from","to","angle"}\`（0=左→右，90=上→下）、
  \`{"type":"image","src","fit":"cover|contain|fill|none","blur":0,"brightness":0,"contrast":1,"saturation":1}\`（可加模糊/压暗/降饱和做海报底图）；也可直接写颜色字符串或图片路径
- **定位**：\`x,y\` + \`anchor\`（图层哪个点落在 x,y 上：\`top-left\`(默认) \`top\` \`top-right\` \`left\` \`center\` \`right\` \`bottom-left\` \`bottom\` \`bottom-right\`）
- **图层类型**
  - \`text\`：\`content\`（\`\\n\` 换行）、\`size\`、\`color\`、\`bold\`(默认 true)、\`italic\`、\`font\`、\`outline\`、\`outline_color\`、\`shadow\`、\`max_chars\`（自动折行宽度，默认 22 中文）、\`letter_spacing\`(px)、\`rotate\`、\`opacity\`
  - \`image\`（别名 \`sticker\`）：\`src\`、\`width\`/\`height\`（只给一个保持比例；都不给用原尺寸）、\`opacity\`、\`rotate\`、\`anchor\`；PNG 透明通道、GIF/WebP 首帧
  - \`rect\`：\`width\`、\`height\`、\`radius\`(圆角)、\`color\`、\`opacity\`、\`stroke\`/\`stroke_color\`/\`stroke_opacity\`、\`rotate\`
  - \`ellipse\`（别名 \`circle\`）：\`width\`/\`height\` 或 \`rx\`/\`ry\`，其余同 rect
  - \`line\`：\`x1,y1,x2,y2\`（画布绝对坐标）、\`width\`(线宽)、\`color\`、\`opacity\`
  - \`arrow\`：同 line，另加 \`head\`（箭头长度，默认 6×线宽）
- **层级**：贴图（image）按数组顺序依次叠加；文字和矢量形状随后统一烧录，所以它们总在贴图之上；文字/形状之间按数组顺序（先写的在下）
- 完整字段见 \`schema/draw.schema.json\`，或 \`video draw --example\` 直接拿模板
- 说明：\`line/arrow\` 用画布绝对坐标；文字多行之间不支持自定义行距（沿用 libass 默认）；ASS 阶段用的是普通 alpha 叠加（没有 screen 之类的混合模式）

## 静态绘图 `video draw`（AI 海报 / 封面 / 合成图）

和 video-cli 绑定的图片合成器：一份 JSON（draw spec）→ 一张任意尺寸的 PNG / JPG / WebP。文字与矢量形状走同一套 libass（描边、阴影、中文换行、字体回退和视频完全一致），贴图走 ffmpeg overlay。

```bash
video draw spec.json                         # 输出 spec.output 或 draw.png
video draw spec.json --out cover.jpg         # 按后缀决定 PNG/JPG/WebP
video draw spec.json --out cover.png --width 1280 --height 720   # 临时改画布尺寸（图层坐标不缩放）
video draw --example                         # 打印一份示例 spec
video draw spec.json --dry-run --json        # 只看 ffmpeg 命令
```

```json
{
  "width": 1920, "height": 1080,
  "background": {"type": "gradient", "from": "#0B1020", "to": "#1B2A4A", "angle": 135},
  "layers": [
    {"type": "image",  "src": "logo.png", "x": 1760, "y": 80, "width": 120, "anchor": "top-right"},
    {"type": "rect",   "x": 120, "y": 742, "width": 520, "height": 4, "color": "#7FA8D8"},
    {"type": "text",   "content": "仰望", "x": 118, "y": 712, "anchor": "bottom-left", "size": 220,
                       "color": "#FFFFFF", "bold": true, "outline": 4, "shadow": 2}
  ]
}
```

- **画布**：`width` / `height` 任意像素（`--width/--height` 可临时覆盖）；输出后缀 `.png` / `.jpg` / `.webp`
- **背景** `background`：`{"type":"color","color":"#..."}`、`{"type":"gradient","from","to","angle"}`（0=左→右，90=上→下）、`{"type":"image","src","fit":"cover|contain|fill|none","blur":0,"brightness":0,"contrast":1,"saturation":1}`（可加模糊/压暗/降饱和做海报底图）；也可直接写颜色字符串或图片路径
- **定位**：`x,y` + `anchor`（图层哪个点落在 x,y 上：`top-left`(默认) `top` `top-right` `left` `center` `right` `bottom-left` `bottom` `bottom-right`）
- **图层类型**
  - `text`：`content`（`\n` 换行）、`size`、`color`、`bold`(默认 true)、`italic`、`font`、`outline`、`outline_color`、`shadow`、`max_chars`（自动折行宽度，默认 22 中文）、`letter_spacing`(px)、`rotate`、`opacity`
  - `image`（别名 `sticker`）：`src`、`width`/`height`（只给一个保持比例；都不给用原尺寸）、`opacity`、`rotate`、`anchor`；PNG 透明通道、GIF/WebP 取首帧
  - `rect`：`width`、`height`、`radius`(圆角)、`color`、`opacity`、`stroke`/`stroke_color`/`stroke_opacity`、`rotate`
  - `ellipse`（别名 `circle`）：`width`/`height` 或 `rx`/`ry`，其余同 rect
  - `line`：`x1,y1,x2,y2`（画布绝对坐标）、`width`(线宽)、`color`、`opacity`
  - `arrow`：同 line，另加 `head`（箭头长度，默认 6×线宽）
- **层级**：贴图（image）按数组顺序依次叠加；文字和矢量形状随后统一烧录，所以它们总在贴图之上；文字/形状之间按数组顺序（先写的在下）
- 完整字段见 `schema/draw.schema.json`，或 `video draw --example` 直接拿模板
- 说明：`line/arrow` 用画布绝对坐标；多行文字不支持自定义行距（沿用 libass 默认）；ASS 阶段用普通 alpha 叠加（没有 screen 之类混合模式）
- 避坑：底图如果自带大量文字（截图、文档、终端画面），先 `blur` 调大（≥8）或 `brightness` 压暗（-0.4 以下），或在其上盖一层半透明 `rect` 蒙版，否则会和前景标题叠在一起显得乱

## 录屏 / 录音 `video record`

Windows 上走 **gdigrab（画面）+ dshow（声音）**，需要**带这些采集设备的本机 ffmpeg**（默认容器里没有桌面，录不了屏；`VCLI_FFMPEG` 可指向本机 ffmpeg.exe，`VCLI_FFPROBE` 同理）。

```bash
video devices                       # 列出视频/音频设备，并自动识别 系统声 / 麦克风
video record --mode screen   --duration 10 --audio mic
video record --mode window   --title "记事本" --duration 10
video record --mode region   --region 100,100,640,360 --duration 10 --audio both
video record --mode audio    --duration 30 --audio mic --out voice.wav
video record --mode screen --at 14:30 --duration 60 --audio none   # 定时启动
```

- `--audio none|system|mic|both`：系统声（立体声混音 / Virtual Audio …）与麦克风；设备名自动识别，`--system` / `--mic` 可覆盖
- `--size WxH` 缩放输出、`--fps` 帧率、`--duration` 定长、`--at HH:MM[:SS]` 定时启动（今天已过则明天）
- `--out` 默认 `record.mp4`（`--mode audio` 为 `record.wav`）；wav/mp3 直接音频编码
- `--encoder` 默认 libx264；本机 ffmpeg 的 libx264 不可用时 Windows 自动回退 `h264_mf`（部分定制构建如剪映自带 ffmpeg）
- `--dry-run` 只打印 ffmpeg 命令不录；需要带 dshow 的 ffmpeg（普通的 Windows 构建通常都有）

## 网络音频采集

`video download <url> --audio-only` 自动分流：

- **B 站**（bilibili.com / b23.tv / BV 号）：用 `bilic`（容器镜像内置 `vendor/bin/bilic-linux-x86_64`；也可 `VCLI_BILIC` 指定）。`--audio-only` → bilic `video download --audio-only`，输出 m4a
- **其它站点**：用 `yt-dlp`（PATH，或 `python -m yt_dlp`）。`--audio-only` → `-f ba/b` 保留原格式不转码（避免本机缺 mp3 编码器失败）；需要 wav 再 `video audio`
- 本机需要 `yt-dlp`（`pip install yt-dlp` 即可）；B 站的 bilic 只有 Linux 二进制，本机走 yt-dlp 或 `docker run` 里的 bilic

## 音频分析 `video analyze`

`video analyze <音频|视频>` 直接分析（不必先抽音轨），纯标准库 + ffmpeg，不需要 numpy：

- `bpm`：自相关定速（70–190 可调，优先 90–160，含八度修正）
- `beats`：Ellis 风格 DP 跟拍 —— `score(i)=onset(i)+max[score(i-τ)−λ(ln(τ/P))²]`，允许局部变速；给出为**声音实际发生的时间**（已补回 30ms 能量窗口的 ~20ms 提前量）
- `accents`：起音曲线局部峰（强度 ≥ 分位阈值、间距 ≥ `--min-gap`，默认 0.34s）
- `sections`：每 2s 电平块，找前后 6s 平均电平跳变 ≥1.2dB 的段落边界
- `--scenes N`：按拍点把全曲切成 N 段建议时长（切点吸到拍上）→ `scene_durations`

所有结果都可直接读进 `job.json`（`--json` 后取字段）。相机抖动、重音脉动可直接用 `hits: [[t, amp], ...]`（见上文 `pulse`）；`beats` 与 `accents` 用同一套 `onset` 计算，方便卡在同一击点上。

## 扩展（vcli/extensions，10 个模块）

`video extensions` 列出可用状态；纯算法模块已接到命令行，AI 模块按需 lazy import：

| 模块 | 接入口 | 说明 |
| --- | --- | --- |
| `audio_beatmatch` | `video beat <音频> [--scenes N]` | BPM、起音点（ffmpeg astats 法，非 librosa），可选 N 幕建议时长 |
| `scene_selector` | `video select <目录...>` | 按颜色/时长/多样性评分自动挑素材生成 scenes |
| `autocrop` | `video autocrop <媒体>` | YOLOv8 主体检测 → crop 滤镜串（需 ultralytics + opencv） |
| `speech_ai` | 库：`transcribe(audio)` | WhisperX 词级转写（需 whisperx） |
| `chromium_subs` | 库：`render_karaoke_text_via_chromium` | headless Chromium 动画字幕（需 playwright） |
| `wordtiming` / `temporal_math` / `spatial_math` / `ffmpeg_filter_builder` | 库 | 词级时间戳、帧/秒与时间线运算、几何布局、filter 字符串构造 |
| `runtime` | 内部 | AI 运行时自动安装与 lazy import |

`video beat` 用的是「每秒 RMS 过阈值」的粗略 onset，**不是**逐音符的节拍跟踪；需要精确 BPM/重音时用 `beat_dp` 那类方法或外部 librosa。`video select` / `video beat` / `video autocrop` 依赖 ffprobe/ffmpeg 或 ultralytics，缺依赖时返回 `E3001` 并带安装提示。

## AI 使用建议

1. 先 `video doctor --json`，确认 `ffmpeg`、`libass`、字体可用
2. 用 `video schema` 获取字段全集，生成 `job.json`
3. **先 `video render job.json --dry-run --json`** 检查时间轴与命令，再正式渲染
4. 解析 stdout 的 JSON；stderr 的 `progress/scene_done` 事件可用于展示进度
5. 出错按 `error.code` 分支处理：
   - `E1001` 参数/JSON 错误（看 `details.errors`）
   - `E1002` 素材缺失
   - `E2001` ffmpeg 失败（`--verbose` 看日志）
   - `E3001` 缺依赖 / `E3002` 缺字体
   - `E4001` TTS/ASR/下载失败

## 目录

```
video-cli/
├── bin/video              # 启动器
├── vcli/                  # CLI、job 校验、ASS、渲染、外部接口
├── schema/job.schema.json # job 规范
├── examples/              # 示例 job
├── vendor/                # 离线依赖（fetch_deps.sh 生成）
├── scripts/               # 依赖抓取/安装/冒烟测试
├── Dockerfile
└── README.md
```

## 已知限制

- 场景内的视频音频默认不保留，只使用 `audios` / `bgm`
- 倒放（`reverse`）会把整段读入内存，适合短片
- 未启用硬件编码；默认 libx264（可用 `video.encoder` 覆盖，如 libx265 / libvpx-vp9）；中间片段切片仍固定 libx264，只有最终编码走所选编码器
- 视频素材与输出分辨率不一致时按 `fit` 处理；高码率 4K 长片建议拆段渲染

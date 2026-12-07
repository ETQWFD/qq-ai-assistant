"""自带的图/视频/表情包生成：不依赖第三个服务也能产出素材。

- 表情包：PIL 画一张带梗文字的小图（渐变底 + 大 emoji + 文案），存 data/stickers_generated
- 视频：把一张图用 ffmpeg zoompan 运镜成 4 秒竖版 mp4（可选先让 AI 画图，再动起来）
"""
from __future__ import annotations

import random
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STICKER_DIR = ROOT / "data" / "stickers_generated"
VIDEO_DIR = ROOT / "data" / "media" / "generated"

_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

MOODS = {
    "happy": ("#FFB347", "#FF7043", "😆"),
    "shy": ("#F8BBD0", "#CE93D8", "😳"),
    "tired": ("#90A4AE", "#546E7A", "😪"),
    "cheer": ("#81D4FA", "#4FC3F7", "💪"),
    "love": ("#F48FB1", "#F06292", "🥰"),
    "speechless": ("#B0BEC5", "#78909C", "😑"),
}


def _rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _font(size: int):
    from PIL import ImageFont
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def make_sticker(text: str, mood: str = "happy", size: int = 480) -> Path | None:
    """画一张表情包，返回文件路径；PIL 不可用时返回 None。"""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None
    text = (text or "在呢").strip()[:12]
    top_hex, bottom_hex, emoji = MOODS.get(mood, MOODS["happy"])
    top, bottom = _rgb(top_hex), _rgb(bottom_hex)
    img = Image.new("RGB", (size, size), top)
    draw = ImageDraw.Draw(img)
    for y in range(size):
        ratio = y / size
        color = tuple(int(top[i] * (1 - ratio) + bottom[i] * ratio) for i in range(3))
        draw.line([(0, y), (size, y)], fill=color)

    font_emoji = _font(int(size * 0.42))
    font_text = _font(int(size * 0.16))
    emoji_img = Image.new("RGB", (size, int(size * 0.5)), bottom)
    edraw = ImageDraw.Draw(emoji_img)
    edraw.text((size // 2, int(size * 0.24)), emoji, font=font_emoji, anchor="mm", fill="#FFFFFF")
    img.paste(emoji_img, (0, int(size * 0.04)))

    # 文案底：半透明白条
    bar_h = int(size * 0.22)
    bar = Image.new("RGBA", (int(size * 0.86), bar_h), (255, 255, 255, 200))
    mask = Image.new("L", bar.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, bar.size[0], bar.size[1]], radius=bar_h // 2, fill=255)
    img.paste(bar, (int(size * 0.07), int(size * 0.66)), mask)
    draw.text((size // 2, int(size * 0.66) + bar_h // 2), text,
              font=font_text, anchor="mm", fill="#3A2E2E")

    STICKER_DIR.mkdir(parents=True, exist_ok=True)
    name = f"sticker_{mood}_{int(time.time() * 1000) % 10 ** 8}.png"
    path = STICKER_DIR / name
    img.save(path, "PNG")
    return path


def _ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def image_to_video(image: Path, seconds: float = 4.0, width: int = 720, height: int = 960) -> Path | None:
    """一张图运镜成竖版 mp4（缓慢推近），返回路径。"""
    exe = _ffmpeg()
    if not exe or not Path(image).exists():
        return None
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    out = VIDEO_DIR / f"clip_{int(time.time() * 1000) % 10 ** 8}.mp4"
    fps = 25
    frames = int(seconds * fps)
    vf = (
        f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
        f"crop={width * 2}:{height * 2},"
        f"zoompan=z='min(zoom+0.0006,1.15)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d={frames}:s={width}x{height}:fps={fps},format=yuv420p"
    )
    cmd = [exe, "-y", "-loop", "1", "-i", str(image), "-vf", vf, "-t", f"{seconds}",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-movflags", "+faststart", str(out)]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
    except Exception:
        return None
    return out if out.exists() and out.stat().st_size > 1024 else None


def random_prompt(mood: str | None = None) -> str:
    pool = {
        "scene": ["傍晚的城市天台，橘色晚霞，胶片质感", "下雨的窗边，一杯热咖啡，暖光",
                  "深夜书桌，一盏小灯，安静的街景", "海边的清晨，薄雾，淡蓝色调"],
        "cat": ["一只橘猫趴在窗台上晒太阳", "一只小猫戴着围巾看雪", "橘猫抱着毛线团"],
        "mood": ["一张治愈系插画，温柔的配色，简单干净", "一张手绘风小画，留白很多，安静"],
    }
    key = mood if mood in pool else random.choice(list(pool))
    return random.choice(pool[key])


def mood_of(text: str) -> str:
    text = (text or "").lower()
    table = [("love", ("喜欢", "爱你", "想你", "抱抱")), ("tired", ("累", "困", "睡", "加班")),
             ("cheer", ("加油", "冲", "面试", "考试")), ("speechless", ("无语", "离谱", "服了")),
             ("shy", ("害羞", "不好意思", "脸红")), ("happy", ("哈哈", "笑死", "开心", "好耶"))]
    for mood, keys in table:
        if any(k in text for k in keys):
            return mood
    return "happy"


__all__ = ["make_sticker", "image_to_video", "random_prompt", "mood_of", "STICKER_DIR"]

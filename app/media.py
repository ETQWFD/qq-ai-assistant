"""消息媒体能力：语音合成、图片下载转 data-uri、表情包挑选。"""
from __future__ import annotations

import asyncio
import base64
import mimetypes
import random
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import httpx

from .config import ROOT

try:  # 可选依赖，缺失时自动降级
    import edge_tts  # type: ignore
    _EDGE_OK = True
except Exception:  # pragma: no cover
    edge_tts = None  # type: ignore
    _EDGE_OK = False


FFMPEG = shutil.which("ffmpeg")


class TTSEngine:
    """语音合成：edge-tts → wav，失败返回 None 并让上层降级为文字。"""

    def __init__(self, cache_dir: Path | None = None) -> None:
        self.cache_dir = cache_dir or (ROOT / "data" / "voice")
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    @property
    def available(self) -> bool:
        return _EDGE_OK and bool(FFMPEG)

    def status(self) -> dict:
        return {
            "engine": "edge-tts" if _EDGE_OK else "未安装",
            "ffmpeg": bool(FFMPEG),
            "available": self.available,
            "hint": "" if self.available else "pip install edge-tts，并确保系统已安装 ffmpeg",
        }

    async def synthesize(self, text: str, voice: str = "zh-CN-XiaoxiaoNeural",
                         rate: str = "+0%") -> Path | None:
        if not self.available or not text.strip():
            return None
        text = text.strip()[:400]
        stamp = f"{int(time.time() * 1000)}-{random.randint(100, 999)}"
        mp3 = self.cache_dir / f"{stamp}.mp3"
        wav = self.cache_dir / f"{stamp}.wav"
        try:
            communicate = edge_tts.Communicate(text, voice=voice, rate=rate)
            await asyncio.wait_for(communicate.save(str(mp3)), timeout=25)
            proc = await asyncio.create_subprocess_exec(
                FFMPEG, "-y", "-i", str(mp3), "-ar", "24000", "-ac", "1", str(wav),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=20)
            mp3.unlink(missing_ok=True)
            if wav.exists() and wav.stat().st_size > 512:
                return wav
            return None
        except Exception:
            mp3.unlink(missing_ok=True)
            wav.unlink(missing_ok=True)
            return None
        finally:
            self._gc()

    def _gc(self, keep: int = 60) -> None:
        files = sorted(self.cache_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            old.unlink(missing_ok=True)


def file_to_base64_uri(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"base64://{data}" if mime.startswith(("audio", "image")) else f"file://{path}"


async def image_to_data_uri(url: str, limit: int = 6 * 1024 * 1024) -> str | None:
    """把 QQ 图片转成视觉模型可直接吃的 data-uri。"""
    if not url:
        return None
    if url.startswith("data:"):
        return url
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code >= 400:
                return None
            blob = resp.content
            if len(blob) > limit:
                return None
            mime = resp.headers.get("content-type", "image/jpeg").split(";")[0]
            if not mime.startswith("image/"):
                mime = "image/jpeg"
            return f"data:{mime};base64,{base64.b64encode(blob).decode('ascii')}"
    except Exception:
        return None


class StickerLibrary:
    """本地表情包库：按文件名关键词命中情绪。"""

    def __init__(self, folder: str | Path) -> None:
        self.folder = Path(folder)
        if not self.folder.is_absolute():
            self.folder = ROOT / self.folder

    def ensure(self) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        return self.folder

    def pick(self, keyword: str = "") -> Path | None:
        self.ensure()
        exts = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
        files = [p for p in self.folder.iterdir() if p.suffix.lower() in exts]
        if not files:
            return None
        if keyword:
            hits = [p for p in files if keyword in p.stem]
            if hits:
                return random.choice(hits)
        return random.choice(files)

    def count(self) -> int:
        self.ensure()
        return len([p for p in self.folder.iterdir()
                    if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".gif", ".webp"}])

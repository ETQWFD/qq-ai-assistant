"""图片 / 视频素材库与 AI 画图（OpenAI 兼容 /images/generations）。"""
from __future__ import annotations

import base64
import mimetypes
import random
import re
import time
from pathlib import Path

import httpx

from .config import ROOT

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".gif"}


def _abs(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else ROOT / p


def to_base64_uri(path: Path) -> str:
    """OneBot 通用文件引用：base64:// 让协议端不依赖本机路径。"""
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if not mime.startswith(("image/", "video/", "audio/")):
        mime = "application/octet-stream"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"base64://{data}"


class MediaLibrary:
    def __init__(self, images_dir: str, videos_dir: str) -> None:
        self.images_dir = _abs(images_dir)
        self.videos_dir = _abs(videos_dir)
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.videos_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ #
    def _folder(self, kind: str) -> Path:
        return self.images_dir if kind == "image" else self.videos_dir

    def list(self, kind: str = "image") -> list[dict]:
        folder = self._folder(kind)
        exts = IMAGE_EXT if kind == "image" else VIDEO_EXT
        items = []
        for p in sorted(folder.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file() and p.suffix.lower() in exts:
                stat = p.stat()
                items.append({
                    "name": p.name, "size_kb": round(stat.st_size / 1024, 1),
                    "added": stat.st_mtime, "kind": kind,
                })
        return items

    def counts(self) -> dict:
        return {"images": len(self.list("image")), "videos": len(self.list("video"))}

    def add(self, kind: str, filename: str, blob: bytes) -> dict:
        if not blob:
            raise ValueError("文件为空")
        if len(blob) > 40 * 1024 * 1024:
            raise ValueError("文件超过 40MB")
        safe = re.sub(r"[^\w\u4e00-\u9fa5.\-]", "_", Path(filename).name)[:80] or f"{kind}.bin"
        exts = IMAGE_EXT if kind == "image" else VIDEO_EXT
        if Path(safe).suffix.lower() not in exts:
            raise ValueError(f"不支持的格式，只接受 {'/'.join(sorted(exts))}")
        target = self._folder(kind) / safe
        stem, suffix = target.stem, target.suffix
        i = 1
        while target.exists():
            target = self._folder(kind) / f"{stem}-{i}{suffix}"
            i += 1
        target.write_bytes(blob)
        return {"name": target.name, "size_kb": round(len(blob) / 1024, 1), "kind": kind}

    def delete(self, kind: str, name: str) -> bool:
        target = (self._folder(kind) / Path(name).name)
        if target.exists() and target.is_file():
            target.unlink()
            return True
        return False

    def pick(self, kind: str, keyword: str = "") -> Path | None:
        items = self.list(kind)
        if not items:
            return None
        exts = IMAGE_EXT if kind == "image" else VIDEO_EXT
        files = [self._folder(kind) / it["name"] for it in items if Path(it["name"]).suffix.lower() in exts]
        if not files:
            return None
        if keyword:
            hits = [p for p in files if keyword.lower() in p.stem.lower()]
            if hits:
                return random.choice(hits)
        return random.choice(files)


class ImageGenerator:
    def __init__(self, cfg) -> None:
        self.cfg = cfg

    @property
    def ready(self) -> bool:
        return bool(self.cfg.enabled and self.cfg.api_key and self.cfg.model)

    @property
    def free_ready(self) -> bool:
        return bool(self.cfg.enabled and not self.ready
                    and getattr(self.cfg, "free_fallback", False))

    def _url(self) -> str:
        base = (self.cfg.base_url or "").strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            base = "https://" + base
        if not base.endswith("/images/generations"):
            base += "/images/generations"
        return base

    async def generate(self, prompt: str) -> tuple[Path | None, str]:
        """返回 (本地图片路径, 错误信息)。"""
        if not self.ready:
            if self.free_ready:
                return await self._free_generate(prompt)
            return None, "未启用或未配置画图模型"
        prompt = prompt.strip()[:600]
        payload = {
            "model": self.cfg.model,
            "prompt": prompt,
            "size": self.cfg.size or "1024x1024",
            "n": 1,
            "response_format": "b64_json",
        }
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"}
        try:
            async with httpx.AsyncClient(timeout=120) as client:
                resp = await client.post(self._url(), json=payload, headers=headers)
                if resp.status_code >= 400:
                    # 部分服务不支持 response_format，退回 url 模式
                    payload.pop("response_format", None)
                    resp = await client.post(self._url(), json=payload, headers=headers)
                if resp.status_code >= 400:
                    return None, f"HTTP {resp.status_code}: {resp.text[:160]}"
                data = resp.json()
                item = (data.get("data") or [{}])[0]
                blob = None
                if item.get("b64_json"):
                    blob = base64.b64decode(item["b64_json"])
                elif item.get("url"):
                    img = await client.get(item["url"])
                    if img.status_code < 400:
                        blob = img.content
                if not blob:
                    return None, "接口没有返回图片"
                folder = _abs("data/media/generated")
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / f"gen-{int(time.time() * 1000)}.png"
                path.write_bytes(blob)
                return path, ""
        except Exception as exc:
            return None, f"{type(exc).__name__}: {exc}"

    async def _free_generate(self, prompt: str) -> tuple[Path | None, str]:
        """免密钥公共画图：不用 Key，内容会经过第三方；失败就返回错误让上层退化。"""
        from urllib.parse import quote
        prompt = (prompt or "一张温暖的插画").strip()[:300]
        try:
            w, h = (self.cfg.size or "1024x1024").replace("×", "x").split("x")[:2]
        except Exception:
            w, h = "1024", "1024"
        url = (f"https://image.pollinations.ai/prompt/{quote(prompt)}"
               f"?width={w}&height={h}&nologo=true&model=flux")
        try:
            async with httpx.AsyncClient(timeout=120, follow_redirects=True) as client:
                resp = await client.get(url)
            if resp.status_code >= 400 or not resp.content:
                return None, f"公共画图接口 HTTP {resp.status_code}"
            folder = _abs("data/media/generated")
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"free-{int(time.time() * 1000)}.png"
            path.write_bytes(resp.content)
            return path, ""
        except Exception as exc:
            return None, f"公共画图接口失败：{type(exc).__name__}: {exc}"

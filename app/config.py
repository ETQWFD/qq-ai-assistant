"""配置模型与本地加密存储。

账号密码 / API Key / Access Token 一律加密后落盘（Fernet，密钥文件与配置分离，
权限 0600），读取接口只返回掩码，明文不会出现在日志里。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, Field, field_validator

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG_FILE = DATA_DIR / "config.json"
KEY_FILE = DATA_DIR / ".secret.key"
LOG_DIR = DATA_DIR / "logs"

MASK = "••••••••"


# --------------------------------------------------------------------------- #
# 加密层
# --------------------------------------------------------------------------- #
def _key() -> bytes:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if KEY_FILE.exists():
        return KEY_FILE.read_bytes().strip()
    key = base64.urlsafe_b64encode(hashlib.sha256(secrets.token_bytes(32)).digest())
    KEY_FILE.write_bytes(key)
    try:
        os.chmod(KEY_FILE, 0o600)
    except OSError:
        pass
    return key


_fernet = Fernet(_key())
_lock = threading.RLock()


def encrypt(plain: str) -> str:
    if not plain:
        return ""
    return "enc:v1:" + _fernet.encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    if not token:
        return ""
    if not token.startswith("enc:v1:"):
        # 兼容手工写进配置文件的明文，读取时自动升级
        return token
    try:
        return _fernet.decrypt(token[7:].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return MASK
    return f"{value[:2]}{MASK}{value[-2:]}"


# --------------------------------------------------------------------------- #
# 配置模型
# --------------------------------------------------------------------------- #
class QQConfig(BaseModel):
    """QQ 账号与协议端（OneBot v11）连接参数。"""

    account: str = ""
    password: str = ""  # 落盘加密
    platform: Literal["onebot", "official"] = "onebot"
    login_mode: Literal["password", "qrcode"] = "password"
    protocol: Literal["napcat", "lagrange", "custom"] = "napcat"
    ws_url: str = "ws://127.0.0.1:3001"
    http_url: str = "http://127.0.0.1:3000"
    access_token: str = ""  # 落盘加密
    # —— QQ 开放平台官方机器人（QQ Bot API v2）——
    app_id: str = ""
    app_secret: str = ""      # 落盘加密
    api_base: str = "https://api.sgroup.qq.com"
    token_url: str = "https://bots.qq.com/app/getAppAccessToken"
    sandbox: bool = False
    owner_only: bool = True   # 只跟自己聊
    owner_id: str = ""        # 绑定后写入，绑定前需要用配对码
    pair_code: str = ""       # 本机 6 位配对码，面板可见
    auto_connect: bool = True

    private_enabled: bool = True
    groups_enabled: bool = True
    group_need_at: bool = True
    whitelist: list[str] = Field(default_factory=list)
    reply_delay_ms: int = 600

    @field_validator("account")
    @classmethod
    def _check_account(cls, v: str) -> str:
        v = v.strip()
        if v and (not v.isdigit() or not 5 <= len(v) <= 12):
            raise ValueError("QQ 号应为 5~12 位数字")
        return v

    @field_validator("ws_url")
    @classmethod
    def _check_ws(cls, v: str) -> str:
        v = v.strip()
        if v and not v.startswith(("ws://", "wss://")):
            raise ValueError("WebSocket 地址需以 ws:// 或 wss:// 开头")
        return v


class AIConfig(BaseModel):
    """OpenAI 兼容接口（可接豆包 / DeepSeek / OpenAI / 本地 Ollama 等）。"""

    base_url: str = "https://ark.cn-beijing.volces.com/api/v3"
    api_key: str = ""  # 落盘加密
    model: str = ""
    vision_model: str = ""
    temperature: float = 0.8
    max_tokens: int = 512
    history_turns: int = 8
    timeout: float = 60.0
    # 没有 Key 时的兜底：免密钥公共模型（会把对话内容发给第三方，可随时关）
    free_fallback: bool = False
    free_url: str = "https://text.pollinations.ai/openai"


class PersonaConfig(BaseModel):
    preset_id: str = "warm"
    nickname: str = "小助手"
    custom_prompt: str = ""
    tone: int = 55  # 0 冷静克制 —— 100 热情外放
    use_emoji: bool = True
    length: Literal["short", "medium", "long"] = "medium"
    catchphrase: str = ""


class CapabilityConfig(BaseModel):
    voice_reply: bool = True
    voice_name: str = "zh-CN-XiaoxiaoNeural"
    voice_rate: str = "+0%"
    voice_probability: int = 40
    image_understand: bool = True
    sticker_reply: bool = True
    sticker_generate: bool = True    # 没有合适表情包时自己画一张
    sticker_probability: float = 0.6        # 一句话戳到笑点时发不发（0~1）
    sticker_generate_probability: float = 0.45  # 现画一张的概率（0~1）
    sticker_dir: str = "data/stickers"
    split_long: bool = True
    max_bubble_chars: int = 180


class ImageGenConfig(BaseModel):
    """可选：让 AI 真的画一张图再发出去（OpenAI 兼容 /images/generations）。"""

    enabled: bool = False
    base_url: str = "https://ark.cn-beijing.volces.com/api/v3"
    api_key: str = ""  # 落盘加密
    model: str = ""
    size: str = "1024x1024"
    free_fallback: bool = False   # 没配 Key 时用免密钥公共画图接口


class MediaConfig(BaseModel):
    images_dir: str = "data/media/images"
    videos_dir: str = "data/media/videos"
    send_image: bool = True
    send_video: bool = True
    max_video_mb: int = 12


class MemoryConfig(BaseModel):
    enabled: bool = True
    persist: bool = True          # 写入 SQLite，重启不丢
    summarize_after: int = 20     # 每累计这么多条消息生成一次摘要
    max_context: int = 12         # 每次带上的历史消息条数
    auto_facts: bool = True       # 自动从对话里挑出值得长期记住的点


class ProactiveConfig(BaseModel):
    """主动找你：定时分享刷到的好东西，或隔久了来一句问候。"""

    enabled: bool = False
    target: str = ""              # 分享给谁：QQ 号 / openid；留空则用白名单第一个或主人
    interval_min: int = 180       # 平均多久来一次
    daily_max: int = 4            # 每天最多几条
    quiet_start: str = "00:00"    # 免打扰开始
    quiet_end: str = "07:30"      # 免打扰结束
    share_videos: bool = True
    share_images: bool = True
    generate_when_empty: bool = True   # 没素材时自己生成图/视频/表情包
    idle_ping_hours: int = 6      # 用户多久没说话就来一句（0 = 关闭）


class AppConfig(BaseModel):
    version: int = 1
    qq: QQConfig = Field(default_factory=QQConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    persona: PersonaConfig = Field(default_factory=PersonaConfig)
    capability: CapabilityConfig = Field(default_factory=CapabilityConfig)
    image_gen: ImageGenConfig = Field(default_factory=ImageGenConfig)
    media: MediaConfig = Field(default_factory=MediaConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    proactive: ProactiveConfig = Field(default_factory=ProactiveConfig)
    # 产品约束：本插件只提供普通聊天模式，工作模式不对外开放
    mode: Literal["chat"] = "chat"
    work_mode_enabled: bool = False
    onboarding_done: bool = False


_SECRET_FIELDS = ("password", "api_key", "access_token")
_SECRET_SECTIONS = {"qq": ("password", "access_token", "app_secret"), "ai": ("api_key",), "image_gen": ("api_key",)}


class ConfigStore:
    def __init__(self, path: Path = CONFIG_FILE) -> None:
        self.path = path
        self._cache: AppConfig | None = None

    # -- 读写 ------------------------------------------------------------- #
    def load(self) -> AppConfig:
        with _lock:
            if self._cache is not None:
                return self._cache
            if not self.path.exists():
                self._cache = AppConfig()
                return self._cache
            raw = json.loads(self.path.read_text("utf-8"))
            for section, fields in _SECRET_SECTIONS.items():
                if isinstance(raw.get(section), dict):
                    for field in fields:
                        raw[section][field] = decrypt(raw[section].get(field, ""))
            self._cache = AppConfig.model_validate(raw)
            return self._cache

    def save(self, cfg: AppConfig) -> AppConfig:
        with _lock:
            payload = cfg.model_dump()
            for section, fields in _SECRET_SECTIONS.items():
                for field in fields:
                    payload[section][field] = encrypt(getattr(getattr(cfg, section), field))
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            self._cache = cfg
            return cfg

    def update(self, patch: dict) -> AppConfig:
        """合并前端提交的片段；掩码值表示"不修改"。"""
        cfg = self.load().model_copy(deep=True)
        for section in ("qq", "ai", "persona", "capability", "image_gen", "media", "memory",
                        "proactive"):
            chunk = patch.get(section)
            if not isinstance(chunk, dict):
                continue
            target = getattr(cfg, section)
            for key, value in chunk.items():
                if key not in target.model_fields:
                    continue
                if key in _SECRET_FIELDS and (value is None or MASK in str(value)):
                    continue
                setattr(target, key, value)
        if "onboarding_done" in patch:
            cfg.onboarding_done = bool(patch["onboarding_done"])
        cfg.mode = "chat"
        cfg.work_mode_enabled = False
        return self.save(cfg)

    # -- 对外视图 ---------------------------------------------------------- #
    def public(self) -> dict:
        raw = self.load()
        cfg = raw.model_dump()
        cfg["qq"]["password"] = mask(raw.qq.password)
        cfg["qq"]["access_token"] = mask(raw.qq.access_token)
        cfg["qq"]["app_secret"] = mask(raw.qq.app_secret)
        cfg["qq"]["has_app_secret"] = bool(raw.qq.app_secret)
        cfg["ai"]["api_key"] = mask(raw.ai.api_key)
        cfg["qq"]["has_password"] = bool(raw.qq.password)
        cfg["ai"]["has_api_key"] = bool(raw.ai.api_key)
        cfg["image_gen"]["api_key"] = mask(raw.image_gen.api_key)
        cfg["image_gen"]["has_api_key"] = bool(raw.image_gen.api_key)
        return cfg


store = ConfigStore()

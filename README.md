# QQ AI 助手

> 给你的 QQ 装一个会聊天、有人格、能发语音和表情包的 AI。
> 本地运行 · 设置面板可视化 · 账号密码加密存储 · 只开普通聊天模式。

![概览](docs/screenshots/0-overview.png)

---

## 这是什么

一个**可独立运行的本地插件应用**：启动后在浏览器里打开一个设置面板（`设置 → QQ 助手配置`），
填好 QQ 号、密码和模型 Key，点「保存并连接」，AI 就在你的 QQ 里正常聊天了。

- 账号：支持账号密码 / 扫码两种方式，密码用 Fernet 加密后存在本机，接口只返回掩码。
- 消息：走标准 **OneBot v11** 协议，对接 NapCat / Lagrange 等协议端，不自研 QQ 私有协议。
- 模式：**只有普通聊天模式**，工作模式在代码层被锁死（`mode="chat"`、`work_mode_enabled=False`），
  AI 会主动拒绝开发、写作、做表这类任务。
- 人格：8 个预设 + 完全自定义，另有语气强度、回复长度、口头禅、emoji 开关。
- 媒体：语音回复（edge-tts → wav）、图片理解（视觉模型）、本地表情包、长消息自动分条。

> 说明：豆包客户端的插件列表由官方控制，任何第三方都无法往里注入一个菜单项。
> 所以这里的「插件」是一个**独立应用 + 同样的设置面板**，功能上等价于你描述的形态：
> 装好、填账号、确认，然后就能在 QQ 里和 AI 聊天。

## 界面

| QQ 助手配置 | 人物性格 |
| --- | --- |
| ![配置](docs/screenshots/0-config.png) | ![人格](docs/screenshots/0-persona.png) |

| 消息能力 | 运行日志 |
| --- | --- |
| ![能力](docs/screenshots/0-capability.png) | ![日志](docs/screenshots/0-logs.png) |

窄屏（≤900px）自动切换单列布局，左下角有菜单按钮。

![窄屏](docs/screenshots/07-narrow.png)

---

## 30 秒跑起来

```bash
git clone https://github.com/ETQWFD/qq-ai-assistant.git
cd qq-ai-assistant
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python run.py          # 自动打开 http://127.0.0.1:8765
```

想要语音回复，再补两步：

```bash
pip install edge-tts   # 语音合成
# 并确保系统里有 ffmpeg：Windows 用 winget install Gyan.FFmpeg，macOS 用 brew install ffmpeg
```

没有模型 Key 也能先玩：面板里的「试聊一句」会走**离线演示模式**，人格链路是通的。

## 接入 QQ（两种方式）

### A. 扫码登录（推荐，不保存密码）

1. 安装 [NapCat](https://github.com/NapNeko/NapCatQQ)，按它的文档启动，打开 WebUI。
2. 手机 QQ 扫码登录。
3. NapCat 的「网络配置」里新增：
   - **WebSocket 服务器**：`3001`，Token 可留空（留了就填到面板的 Access Token）。
   - **HTTP 服务器**：`3000`。
4. 面板 →「QQ 助手配置」→ 选「扫码登录」→ 填 QQ 号和 `ws://127.0.0.1:3001` → 保存并连接。

### B. 账号密码

在面板里填 QQ 号 + 密码（加密落盘），协议端仍由 NapCat 负责登录。
QQ 风控较严的账号可能触发滑块验证，这种情况请改用扫码。

> 协议端必须和本应用在同一台机器（或能互相访问），默认端口就是 `3001 / 3000`。

## 配置模型

任意 OpenAI 兼容接口都能用：

| 服务 | 接口地址 | 模型示例 |
| --- | --- | --- |
| 火山方舟（豆包） | `https://ark.cn-beijing.volces.com/api/v3` | 你的推理接入点 ID |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |
| 本地 Ollama | `http://127.0.0.1:11434/v1` | `qwen2.5:7b` |

「视觉模型」留空就复用对话模型；填了才会在读图时切换。

## 人格

| 预设 | 一句话 |
| --- | --- |
| 🌙 温柔知心 | 会听你讲完，再慢慢接话 |
| 🍊 元气少女 | 情绪价值拉满的开心果 |
| 📘 冷静学霸 | 逻辑清晰，话不多但有用 |
| 🌶️ 毒舌损友 | 嘴上不饶人，心里站你这边 |
| ⚡ 中二少年 | 把日常说成史诗 |
| 🐾 猫娘助手 | 软软的，句尾带喵 |
| 💼 商务助理 | 礼貌、简洁、不掉链子 |
| ✍️ 自定义 | 完全按你写的设定来 |

人格不是一句「你是一个温柔的助手」，而是拆成：核心人设 + 语气强度 + 回复长度 + emoji 策略 +
口头禅 + 5 条硬性约束（只闲聊、不假装联网、不输出代码块、不索取隐私、不做敏感表达）。

## 消息能力

- **语音回复**：按概率随机把文字转成语音发送；合成失败自动降级为文字，不会让对话中断。
- **图片理解**：对方发图 → 下载转 data-uri → 交给视觉模型，只根据图里可见内容回应。
- **表情包**：聊到「哈哈 / 笑死 / 离谱」等情绪时，从 `data/stickers/` 随机发一张。
- **分段**：超过设定字数按标点拆成多条气泡，最多 4 条。
- **内置指令**：`/重置` 清空记忆、`/人格` 查看当前人设、`/帮助`。

## 架构

```
┌──────────────┐   WebSocket(OneBot v11)   ┌────────────────────────┐
│  NapCat /    │ ◀───────────────────────▶ │  app/qq/onebot.py      │
│  Lagrange    │   event / action + echo   │  app/qq/brain.py       │
└──────────────┘                           └───────────┬────────────┘
                                                       │ 人格 + 记忆
┌──────────────┐        HTTP /api           ┌──────────▼────────────┐
│  浏览器设置页 │ ◀───────────────────────▶ │  app/main.py (FastAPI) │
│  ui/*        │                           │  app/llm.py            │
└──────────────┘                           │  app/media.py (TTS)    │
                                           │  app/config.py (加密)   │
                                           └────────────────────────┘
```

```
app/
  main.py        FastAPI 路由、机器人生命周期、日志环形缓冲
  config.py      配置模型 + Fernet 加密存储 + 掩码输出
  persona.py     人格预设与系统提示词构造
  llm.py         OpenAI 兼容客户端（多模态 / 重试 / 离线演示）
  media.py       TTS、图片转 data-uri、表情包库
  qq/onebot.py   OneBot v11 客户端（收发、重连、握手预检）
  qq/brain.py    准入控制、上下文、分段、语音/表情发送
ui/              设置面板（原生 HTML/CSS/JS，无构建步骤）
tests/           假协议端 + 假模型 + 13 项端到端断言
scripts/         启动脚本与打包脚本
data/            运行时目录（配置、日志、语音缓存、表情包）
```

## 安全与隐私

- 密码 / API Key / Access Token 用 Fernet 加密写入 `data/config.json`，密钥单独放在
  `data/.secret.key`，两者权限均为 `0600`。
- `GET /api/config` 永远只返回 `••••••••` 掩码；前端提交掩码表示「不修改」。
- 日志不打印凭据，测试里有一条断言专门检查这点。
- 群聊默认「必须 @ 才回复」，可再叠加白名单。
- 删除 `data/` 即彻底清除所有本地数据。

## 自测

```bash
python tests/mock_server.py          # 终端 A：假协议端 :3001 + 假模型 :18080
python run.py --no-browser           # 终端 B：设置面板
python tests/test_e2e.py             # 终端 C：13 项断言
```

```
PASS  配置保存
PASS  机器人启动
PASS  协议端握手
PASS  私聊收到回复
PASS  回复走了人格链路
PASS  回复内容含用户原话
PASS  重复 message_id 不重复回复
PASS  群里没 @ 不插话
PASS  群里 @ 后回复
PASS  内置指令 /重置
PASS  统计已累计
PASS  日志有记录
PASS  日志无明文密钥

13/13 项通过
```

## 打包成可执行文件

```bash
pip install pyinstaller
pyinstaller --noconfirm qq-assistant.spec
# 产物：dist/QQAssistant/QQAssistant（Windows 为 QQAssistant.exe）
```

Windows 一键脚本：`scripts\build_exe.ps1`。

## 常见问题

**连接一直重连？**
先确认 NapCat 已登录 QQ，且 WebSocket 服务器端口是 3001；面板里的「测试协议端」会直接给出原因。

**语音发不出去？**
`/api/meta` 的 `tts.available` 为 false 就说明缺 edge-tts 或 ffmpeg；面板会用红字提示。
部分 NapCat 版本需要自己装 ffmpeg 才能把 wav 转成 QQ 语音。

**AI 回「我这边模型接口刚刚没接上」？**
模型不可用时会这样兜底，不会刷屏报错。去「AI 模型」点「测试模型连通」看具体错误。

**能不能用工作模式？**
不能，这是设计约束：QQ 是聊天场景，插件会明确拒绝开发、写作、做表等任务。

## 免责声明

本项目是本地运行的第三方工具，与腾讯公司无关。请使用自己的账号，遵守 QQ 软件许可协议，
不要用于陌生人批量消息或任何骚扰性用途。协议端（NapCat / Lagrange）的使用风险由其自身文档说明，
账号安全由使用者自行负责。

MIT License.

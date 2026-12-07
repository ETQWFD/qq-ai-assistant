# QQ AI 助手

> 给你的 QQ 装一个会聊天、有人格、记得住你、还能发语音/图片/视频的 AI。
> 装好后在浏览器打开 **http://127.0.0.1:45348** 就是全部设置。

![概览](docs/screenshots/0-overview.png)

---

## 这是什么

一个**本地运行的插件应用**。启动后浏览器自动打开 `127.0.0.1:45348`，你在这里：

1. 选接入方式：**QQ 官方机器人**（填 AppID / AppSecret）或**自建协议端**（QQ 号 + NapCat），点「保存并连接」；
2. 挑一个人格，写好称呼和口头禅；
3. 打开语音 / 图片 / 视频开关，往媒体库丢几张图和一段视频；
4. 回到 QQ，找到这个机器人，正常聊天即可。

- **模式**：只有普通聊天模式。工作模式在代码层锁死（`mode="chat"` / `work_mode_enabled=False`），
  AI 会自己拒绝开发、写作、做表这类任务。
- **记忆**：对话、摘要、长期记忆点落在本机 `data/memory.db`（SQLite），重启、重启电脑都不会丢。
- **媒体**：语音回复（edge-tts → wav）、图片理解、图片/视频发送、AI 画图、表情包、长消息分条；
  没有素材时会**自己生成**：画一张 / 把图运镜成短视频 / 画一张表情包。
- **24 小时在线**：通道掉了 30 秒内自动拉回来，配合 `scripts/keepalive.sh` 或 systemd 可以开机常驻。
- **主动找你**：闲着的时候从分享库挑点东西发你；没素材就现画一张、做一段；太久没说话会来一句。
- **账号**：密码 / API Key 用 Fernet 加密存本机，接口只返回掩码，日志不打印明文。

> 支持两种通道：**QQ 开放平台官方机器人**（AppID/AppSecret）与**自建协议端**（OneBot v11 / NapCat）。
>
> 说明：豆包客户端的「设置」列表由官方控制，第三方无法往里加菜单项（你截图里也确实没有）。
> 所以这里的插件是**独立应用 + 一整套同样的设置界面**，用本机端口 45348 打开，
> 功能上等价于「装个插件 → 多出一个 QQ 助手配置」。

## 界面

| QQ 助手配置 | 人物性格 |
| --- | --- |
| ![配置](docs/screenshots/0-config.png) | ![人格](docs/screenshots/0-persona.png) |

| 消息能力（媒体库 + 画图） | 记忆（摘要 + 记忆点） |
| --- | --- |
| ![能力](docs/screenshots/0-capability.png) | ![记忆](docs/screenshots/0-memory.png) |

| 主动找你（分享库 + 定时） |
| --- |
| ![主动](docs/screenshots/0-proactive.png) |

运行日志会记录收消息、语音、图片、视频、画图的每一步，敏感信息脱敏：

![日志](docs/screenshots/0-logs.png)

窄屏（≤900px）自动单列，左下角有菜单按钮。

![窄屏](docs/screenshots/07-narrow.png)

---

## 30 秒跑起来

```bash
git clone https://github.com/ETQWFD/qq-ai-assistant.git
cd qq-ai-assistant
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pip install edge-tts                                # 想要语音回复再装这个

python run.py          # 打开 http://127.0.0.1:45348
```

系统还需要 `ffmpeg`（语音转码）：Windows `winget install Gyan.FFmpeg`，macOS `brew install ffmpeg`，
Ubuntu `sudo apt install ffmpeg`。没有也能跑，只是语音会自动降级为文字。

### 没有 Key 也能真聊：本机小模型

不想填 API Key、也不想让聊天内容经过第三方，就让 AI 在自己电脑上跑：

```bash
pip install llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
mkdir -p ~/llm
curl -L -o ~/llm/qwen.gguf \
  "https://hf-mirror.com/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf"
bash scripts/local_llm.sh            # 起一个 http://127.0.0.1:8090/v1
```

然后打开面板，在「AI 模型」里点 **一键用本机小模型**，地址是
`http://127.0.0.1:8090/v1`、模型 `qwen2.5-1.5b-instruct`、Key 随便填。
2 核 3G 的机器实测一句 4～6 秒，够正常聊天；不联网、不要 Key、内容不出本机。

> 完全没配模型时还有两层兜底：免密钥公共模型（Pollinations，有频率限制）→ 离线演示语。
> 三条路都断的时候，插件会明确说「模型接口没接上」，而不是假装在聊。

## 接入 QQ（两种方式，面板里切换）

### A. QQ 官方机器人（QQ 开放平台）

1. [q.qq.com](https://q.qq.com) 创建机器人 →「开发设置」拿到 **AppID / AppSecret**。
2. 面板「接入方式」选 **QQ 官方机器人**，填 AppID、AppSecret，保存并连接。
3. 连接成功后右上角变绿，「消息通道」显示 `官方机器人 · AppID`，`/api/status` 里能看到机器人昵称。
4. 第一次私聊：面板会生成 **6 位配对码**，在 QQ 里给机器人发这 6 位数字 → 绑定成主人，
   之后只有你能让它回话（`owner_only`）。换绑/解绑点「重新生成 / 解绑」。

官方接口的几个固有规则，插件已经处理好：

- 回复必须是**被动回复**：自动带上收到消息的 `msg_id` + 递增 `msg_seq`，5 分钟内最多 5 条，超出会失败；
- 图片/视频/语音是**先上传再发送**：`/v2/users/{openid}/files` 传 `file_data` 拿 `file_info`，
  再用 `msg_type=7` 发 `media`；
- 富媒体单条大小与格式受开放平台限制（图片 10MB、视频 30MB 量级，按官方文档为准）；
- 群聊只有被 @ 才会推事件，且群消息里拿到的是 `member_openid`，不是 QQ 号。

没上线的机器人只能被开发者/沙箱成员私聊，先在开放平台把自己的号加进沙箱或提交审核。

### B. 自建协议端（OneBot v11）

1. 安装 [NapCat](https://github.com/NapNeko/NapCatQQ)，启动并打开它的 WebUI。
2. 手机 QQ 扫码登录（推荐，不需要在插件里存密码）。
3. NapCat「网络配置」里加两个服务：**WebSocket 服务器 3001**、**HTTP 服务器 3000**。
4. 面板「接入方式」选 **自建协议端**，填 QQ 号、`ws://127.0.0.1:3001` →「保存并连接」。

也可以在面板里选「账号密码」，密码会加密存本机；QQ 风控较严的号可能弹滑块，那就改扫码。

## 主动找你

「主动找你」页可以开一个轻量的主动分享：

| 设置 | 说明 |
| --- | --- |
| 平均间隔 / 每天最多 | 180 分钟一次、每天最多 4 条，带随机抖动，不会像定时播报 |
| 免打扰 | 默认 00:00–07:30 不打扰 |
| 分享视频 / 图片 | 决定从分享库挑哪类 |
| 没素材时自己生成 | AI 画一张 → 可选运镜成 4 秒视频 → 表情包兜底 |
| 多久没说话来一句 | 默认 6 小时，0 关闭 |

「分享库」里可以放三类东西：视频、图片、文字/链接。填 `path` 会直接发文件，只填 `url` 就发链接加一句点评。

> 官方机器人不允许主动消息（必须被动回复）。这时插件会把内容**排队**，等你下次说话时跟着回复一起发出去；
> 换成真号（OneBot / NapCat）之后就是真正的主动推送了。

## 自己生成图、视频、表情包

- **AI 画图**：说「画一只橘猫」，走 OpenAI 兼容 `/images/generations`，画好直接发。
- **自己做的视频**：视频库为空时，先画一张（或拿图库的图），再用 ffmpeg `zoompan` 做 4 秒竖版 mp4 发出去；
  面板「消息能力」或 `/api/creator/video` 也能手动生成。
- **自己做的表情包**：命中笑点/累了/无语这些情绪时，用 PIL 现画一张带梗文字的小图（渐变底 + emoji + 文案），
  存在 `data/stickers_generated/`，比固定表情包更贴身。

## 24 小时在线

- 进程内有看门狗：每 30 秒检查通道，掉了自动重连（面板「运行状态」里能看到重连次数增长）。
- 进程外：

```bash
# 方式零（推荐，容器/云主机）：挂到 supervisor，进程挂了自动拉起
sudo bash scripts/install-supervisor.sh

# 方式一：脚本守护（掉进程就重开）
nohup scripts/keepalive.sh &

# 方式二：systemd 用户服务（开机自启 + 崩溃重启）
mkdir -p ~/.config/systemd/user
cp scripts/qq-ai-assistant.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now qq-ai-assistant
loginctl enable-linger $USER
```

> 云主机会重启，重启后没人拉起就是「离线」。所以推荐上面的 supervisor 方式：
> 开机自启 + 崩溃重拉，本机模型也由 keepalive 一起带起来。

## 记忆是怎么存的

| 存什么 | 存哪 | 说明 |
| --- | --- | --- |
| 每个联系人的对话 | `data/memory.db` 的 `messages` 表 | 每次回复都会写入，重启不丢 |
| 对话摘要 | `sessions.summary` | 每累计 N 条消息（默认 8）自动压缩成 100 字以内 |
| 长期记忆点 | `facts` 表 | 自动从「我叫…」「我在…做…」「我喜欢…」里提取，也能在面板手动加 |

回复时会把「摘要 + 记忆点 + 最近 N 条消息」一起交给模型，所以 TA 会记得你叫阿澈、在杭州做设计、
喜欢手冲咖啡，而不是每次都重新认识你。

面板「记忆」页可以：看每段对话、看摘要、加/删记忆点、一键清空某人的记忆。

## 图片、视频与画图

- 在「消息能力 → 图片与视频」里打开开关，然后把图/视频拖进媒体库（也支持按钮上传）。
- 聊天里说「发张图给我看看」「来段视频」，AI 会先回一句话，再从媒体库挑一个发过去。
- 配了 **AI 画图**（OpenAI 兼容 `/images/generations`）后，说「画一只橘猫」会现场画一张再发。
- 画图没开、图库也空的时候，会用表情包引擎现做一张发过去，不会让你「要图没图」。
- 也支持指令：`/画 一只橘猫`、`/图`、`/视频`。

QQ 端语音/视频用的是 OneBot 的 `record` / `video` 段，文件以 `base64://` 传输，
不依赖协议端能否读到你本机的路径。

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

人格 = 核心人设 + 语气强度 + 回复长度 + emoji 策略 + 口头禅 + 5 条硬性约束
（只闲聊、不假装联网、不输出代码块、不索取隐私、不做敏感表达）。

## 架构

```
┌──────────────┐   WebSocket(OneBot v11)   ┌────────────────────────┐
│  NapCat /    │ ◀───────────────────────▶ │  app/qq/onebot.py      │
│  Lagrange    │   event / action + echo   │  app/qq/brain.py       │
└──────────────┘                           └───────┬────────────────┘
                                                   │ 人格 + 记忆
┌──────────────┐        HTTP /api           ┌──────▼────────────────┐
│ 浏览器 45348  │ ◀───────────────────────▶ │  app/main.py (FastAPI) │
│  ui/*        │                           │  llm.py / media.py     │
└──────────────┘                           │  memory.py / media_lib │
                                           │  config.py（加密）      │
                                           └───────────────────────┘
```

```
app/
  main.py        FastAPI 路由、机器人生命周期、日志环形缓冲
  config.py      配置模型 + Fernet 加密存储 + 掩码输出
  persona.py     人格预设与系统提示词（含记忆注入）
  llm.py         OpenAI 兼容客户端（多模态 / 重试 / 离线演示）
  memory.py      SQLite 记忆：会话、消息、摘要、记忆点
  media.py       TTS、图片转 data-uri、表情包库
  media_lib.py   图片/视频素材库、AI 画图客户端
  qq/onebot.py   OneBot v11 客户端（收发、重连、握手预检）
  qq/official.py QQ 开放平台官方机器人（token、网关、被动回复、富媒体上传）
  qq/brain.py    准入、主人绑定、记忆、意图、分段、语音/图片/视频发送
  proactive.py   主动分享：分享库、免打扰、每日上限、被动排队补发
  creator.py     自带创作：PIL 表情包、ffmpeg 图片运镜成视频
  local_llm.py   本地小模型服务（OpenAI 兼容，给「不要 Key」准备的）
ui/              设置面板（原生 HTML/CSS/JS，无构建步骤）
tests/           假协议端 + 假开放平台 + 假模型；24 + 25 + 16 项端到端断言
data/            config.json / memory.db / 素材 / 日志（密钥不入库）
```

## 安全与隐私

- 密码 / API Key / Access Token 用 Fernet 加密写入 `data/config.json`，密钥单独放在
  `data/.secret.key`，两者权限 `0600`。
- `GET /api/config` 永远只返回 `••••••••` 掩码；前端提交掩码表示「不修改」。
- 日志不打印凭据，测试里有一条断言专门检查。
- 群聊默认「必须 @ 才回复」，可再叠加白名单。
- 删除 `data/` 即彻底清除所有本地数据（含记忆）。

## 自测

```bash
python tests/mock_server.py          # 终端 A：假协议端 :3001 + 假模型 :18080
python run.py --no-browser           # 终端 B：设置面板 45348
python tests/test_e2e.py             # 终端 C：24 项断言
```

```
# 主动分享 + 自带生成（16 项）
python tests/test_proactive.py

PASS  主动分享设置 / 分享库入库 / 手动触发 / 带链接发出 / 发给指定的人 / 已发标记
PASS  空库主动打招呼 / 自带表情包 / 自带视频（4.0s）/ 删除 / 看门狗 30s 内自动拉回在线

16/16 项通过

# 官方机器人（25 项）
python tests/mock_official.py        # 假开放平台 :18081
python tests/test_official.py

PASS  取 token / 网关握手 + READY / 陌生人拦截 / 配对码绑定
PASS  被动回复带 msg_id + msg_seq / 鉴权头 QQBot token / AppID 头
PASS  图片上传(file_type=1)并发出 / 视频(file_type=2) / 语音(file_type=3) / 表情包
PASS  人格链路 / 记忆按 openid 落库 / 指令 / 日志不打印 AppSecret

25/25 项通过

# 自建协议端（24 项）
PASS  配置保存 / 机器人启动 / 协议端握手
PASS  私聊收到文字回复 / 回复走了人格链路 / 回复含用户原话
PASS  重复 message_id 不重复回复 / 群里没 @ 不插话 / 群里 @ 后回复
PASS  内置指令 /重置
PASS  自动记下称呼/城市/喜好
PASS  语音消息发送 / 图片消息发送 / 视频消息发送 / AI 画图并发送
PASS  记忆已落库 / 重启后重新上线 / 重启后记忆不丢 / 新消息继续追加记忆
PASS  手动添加记忆点 / 统计已累计 / 日志有记录 / 日志无明文密钥 / 清空记忆生效

24/24 项通过
```

## 打包成可执行文件

```bash
pip install pyinstaller
pyinstaller --noconfirm qq-assistant.spec
# 产物：dist/QQAssistant/QQAssistant（Windows 为 QQAssistant.exe）
```

Windows 一键脚本：`scripts\build_exe.ps1`。

## 常见问题

**端口被占用？**
`python run.py --port 45349`，面板里所有地址跟着换就行。

**连接一直重连？**
确认 NapCat 已登录 QQ、WebSocket 端口是 3001；面板「测试协议端」会直接给出原因。

**语音发不出去？**
`/api/meta` 的 `tts.available` 为 false 说明缺 edge-tts 或 ffmpeg；面板会用红字提示。

**画图失败？**
检查接口是否支持 `/images/generations`、模型名是否填对；失败会自动退回用媒体库的图。

**记忆太大？**
「记忆」页可以单段清空；`data/memory.db` 也可以整体删除，重启后自动重建。

**官方机器人不回消息？**
先看是否 online；再看开放平台里机器人是否已发布/你本人是否在沙箱名单；私聊第一条必须是面板上的配对码。

**官方机器人发图片失败？**
富媒体要先上传，失败会写进日志（HTTP 状态 + 返回体）；文件过大或格式不支持时会被平台拒绝。

**能不能用工作模式？**
不能，这是设计约束：QQ 是聊天场景，插件会明确拒绝开发、写作、做表等任务。

## 免责声明

本项目是本地运行的第三方工具，与腾讯公司无关。请使用自己的账号，遵守 QQ 软件许可协议，
不要用于陌生人批量消息或任何骚扰性用途。协议端（NapCat / Lagrange）的使用风险由其自身文档说明，
账号安全由使用者自行负责。

MIT License.

# MIRROW · 本地单用户源码骨架

2026-12-28 新增**一键安装启动脚本**（Windows `install-and-start.bat`、macOS/Linux `start-mirrow.sh`）、默认全核心依赖清单 `ai-chat-backend/requirements-core.txt` 与首次启动 **3 步快速配置向导**（称呼/人设、主力模型或本地 Ollama、新环境默认关闭自主漫想与感知并提供「设置 → 常规与对话」模块开关总览）；同步了近期记忆库 V3.12/3.13（仅保留公开认知三书，排除 SCP）、漫想停止原因与结果结算、工作坊主脑直做 HTML（不含本地 AGY/角色锚点）、语音 ElevenLabs/双耳声学后处理、消息与书柜检索、定时任务及移动端网络优选与外部分享更新。

2026-12-17 同步已公开模块的近期迭代：包括 Web 前端「琉璃镜」界面与消息悬浮操作胶囊、`api_sources` 通用渠道与用量治理、语音异步转写、小红书行动回执与电源托管/游戏展示增量更新，以及 Android 心率中继线程化改造；私有、未公开与外设相关模块均未纳入。[本次更新说明](docs/RELEASE_20261217_UPDATE.md)。

2026-12-14 新增**自主电源托管与 Windows 定时唤醒联动**（`windows_power_mcp` + `ai-chat-backend/power_manager` + 漫想 `POWER_SCHEDULE` + 哨兵 4 类苏醒触发与记忆召回 + 前端「AI 的身体 → 电源托管」设置页）。独立的零私有依赖 MCP 包发布在 [Windows Power MCP v0.3.0](https://github.com/EvelynnYu/MIRROW/releases/tag/windows-power-mcp-v0.3.0)（亦随仓库根目录 `windows_power_mcp/` 提供），可通过 MCP 工具或 MIRROW 前端的「AI 的身体 → 电源托管」页面统一管理策略、默认作息、定时计划与历史记录。

2026-12-04 整理了公开版的设备工具、聊天上下文和移动端入口。小衣柜作为独立 MCP 发布，可从[小衣柜发布页](https://github.com/EvelynnYu/MIRROW/releases/tag/wardrobe-mcp-v0.1.0)下载并接入。

2026-11-30 更新了记忆库 Memory V3.1 与认知系统，包括日结事件盒、频次、跨日事件链、聊天召回和书页修订。[更新记录与启用方法](docs/RELEASE_20261130_MEMORY.md)。

2026-11-28 更新了漫想节点、随笔续写和小红书浏览，新增可自行配置的私信活动与 Android 桌面小组件。[本次更新与升级步骤](docs/RELEASE_20261128_WANDER_WIDGET.md)。

2026-11-22 同步了漫想 V3 的规划、事件存储和上下文。使用 10 月版的部署者可在[本次更新记录](docs/RELEASE_20261122_WANDER.md)查看旧入口和升级后的读取方式。

2026-11-21 更新了漫想随笔。进入「机生活 → 媒体 → 随笔」就能翻阅本机写成的作品。想给随笔或重读的一段原文配图，可以接入自己的插画服务。接入方式见[本次更新记录](docs/RELEASE_20261121_WANDER.md)。

完整源码骨架发布于 2026-10-25。另见[目录与范围](docs/DIRECTORY_REVIEW.md)、[骨架发布记录](docs/RELEASE_DRAFT.md)、[部署条件](docs/DEPLOYMENT.md)和[验证边界](docs/VERIFICATION.md)。

MIRROW 面向各自部署的本地单用户：主聊天、上下文、记忆与认知、感知和行动共同构成持续运行的系统。本包提供实现与接入边界，不附赠已经配置好的模型、人格、记忆或设备。

## 源码范围

保留主聊天与消息检索、上下文组装、Memory V2、认知与四路日结、心情、习惯与挂念、日历与任务、漫想、哨兵及感知采集、音乐耳蜗、语音、许愿板、小红书、工具与非生图工坊等源码。普通图片上传、理解和附件展示保留。

共域／朋友圈以既有公开包为范围，对照当前代码同步修复；仍使用明确的宿主接口，不随包提供会客引擎。会客室和留言板仅留未接入的扩展说明／状态边界，不代表已具备完整接入实现。

主应用源码不包含心灵分析室、小剧场、生图途径、SCP 日结及消费链路、淘宝、QQ、跨家群聊／桌游、旧本地群聊和后宫入口。

不包含聊天、画像、认知书正文、日记、相册、录音、声纹、设备绑定、账号、密钥或私人配置。少量随附字体与装饰素材来自此前已公开的通用资源，出处与许可随包保留，不是个人相册。

## 配置与运行边界

后端直接启动默认仅监听 `127.0.0.1`，空访问配置也只允许本机 IPv4/IPv6 回环。手机接入须自行设置监听地址 `HOST` 并登记可信客户端 `ALLOWED_IPS`，或配置既有局域网设备校验；这些是具有本机控制能力的可信设备，不应向公网开放主后端或设置接口。电脑摄像头需设置 `CAMERA_DEVICE_INDEX` 或调用时明确索引，`CAMERA_DEVICE_NAME` 仅为可选标签，无默认设备名。

前后端默认后端端口统一为 `8005`。主应用全部 HTTP/WebSocket 连接统一核验网络准入；浏览器额外核验显式来源，远程前端需配置 `ALLOWED_ORIGINS`。`CORS_ALLOW_ALL` 不再开放来源边界。主后端现行整合链以 Windows 为支持前提，其他平台需适配 Windows 设备工具，不能仅凭 Python 安装成功认定可用。

- 后端入口在 `ai-chat-backend/main.py`，完整依赖清单在 `requirements.txt`（均含 `httpx[socks]` 以兼容 SOCKS 代理），默认全核心依赖清单在 `requirements-core.txt`（一键脚本默认安装，已覆盖主聊天、记忆库与本地语义检索 `sentence-transformers` / `faiss-cpu`、日记、认知三书、公农历双轨日历 `lunar-python`、音乐耳蜗旋律分析 `librosa` / `matplotlib` 与 Edge TTS 等公开核心能力；Linux 无 NVIDIA 显卡时 `start-mirrow.sh` 会先自动安装 CPU 版 PyTorch 以避免拉取数 GB 的 CUDA 依赖；可选硬件、系统专属或浏览器自动化扩展如蓝牙手环 `bleak`、本地麦克风与离线语音声纹 `sounddevice` / `faster-whisper` / `sherpa-onnx`、Playwright 与 Windows 媒体控制 `winrt-*` 等可按需通过 `requirements.txt` 补装）。基础运行环境要求 Python 3.11+ 与 Node.js 22.12+；可直接运行根目录 `install-and-start.bat`（Windows）或 `bash start-mirrow.sh`（macOS/Linux，亦可直接 `./start-mirrow.sh`）自动创建虚拟环境、核验前后端进程与服务身份后打开浏览器 **3 步快速配置向导**（后端启动严格离线不抢跑下载；第 3 步按需一键下载约 95 MB `BAAI/bge-small-zh-v1.5` 精简权重、离线校验并启用中文语义记忆与失败重试；首次空库部署不凭空补全历史日记），`.env` 可先留空并在浏览器向导或「设置 → API 配置」填入模型密钥。当前没有完成干净环境安装、完整主入口启动或日结生命周期联调，不能把源码检查结果当成开箱即用保证。
- 音乐耳蜗与网易云功能在未安装 `pyncm` 时默认通过 `httpx` 公开接口自动回退完成歌曲搜索、歌词抓取及公开音频外链获取，并结合 `requirements-core.txt` 默认安装的 `librosa` / `matplotlib` 运行本地旋律与频谱分析；原 `greats3an/pyncm` 已从 PyPI 与 GitHub 下架且不随本仓打包分发，如需开启网易云扫码登录、歌单管理或区分 `freeTrialInfo` 试听与 VIP 全曲音频，请先激活虚拟环境（如 `ai-chat-backend/.venv`）再从社区维护分支 `https://github.com/lmc2007/pyncmfork` 安装对应已核验提交的 `pyncm 1.8.1`：`pip install "git+https://github.com/lmc2007/pyncmfork.git@cd2c4e52a76a02259d322c8bbd56d050510fdd88"`（或自行安装其他可信来源的 `pyncm >= 1.8.1`）。
- **音乐耳蜗源码位置**：整套部署 MIRROW 已内置完整音乐耳蜗，无需额外单独下载模块；如需拆出复用到自有项目，可按仓库路径按需摘取：耳蜗感知与旋律分析（`ai-chat-backend/music_cochlea/`、`ai-chat-backend/music_monitor.py`）、播放会话与歌单/材料中枢（`ai-chat-backend/music_system/`）、聊天主动工具与可选 MCP（`ai-chat-backend/behavior_scheduler/cloud_music_tool.py`、`ai-chat-backend/music_system/tools.py`、`ai-chat-backend/music_mcp/`）、漫想听歌联动（`ai-chat-backend/wander_manager/music_listening.py`、`music_context_scope.py`、`music_receipt.py`、`music_selection_context.py` 与前端 `ai-chat-frontend/src/components/WanderMusicReceipt.tsx`）、前端音乐中枢与卡片（`ai-chat-frontend/src/components/music/`、`MusicExperiences.tsx`、`MusicLibraryEventCard.tsx`）以及 Android 原生网易云控制与曲尾保护（`ai-chat-frontend/android/app/src/main/java/com/mirrow/app/Netease*.java`）。
- **小红书双通道视频阅读与只读自检**：小红书默认跳过全屏视频；如需开启双通道视频阅读，可在「设置 → 互动 → 小红书视频阅读」打开总开关，按需准备系统可选工具 `ffmpeg`/`ffprobe`（本地关键帧拼图/抽帧与音轨提取）、`scrcpy`（同步录制手机画面与设备内录音频，未安装或受限时自动回退无声录屏或定时截屏）及可选 `faster-whisper` 语音转写；另可通过 `python -m xhs_interactions.doctor` 执行只读环境与实时控件树诊断。
- Web 前端在 `ai-chat-frontend`。可执行 `npm ci --ignore-scripts`、`node --test tests/public-scope.test.mjs`、`npm run build`。前端开发服务默认仅监听 `127.0.0.1:5173`（避免受限环境绑定 `0.0.0.0` 报错及默认暴露）；如需手机或局域网浏览器访问，启动前设置环境变量 `MIRROW_FRONTEND_HOST=0.0.0.0`（或使用 `npm run dev -- --host 0.0.0.0`）。桌面浏览器默认连接本机后端；手机端需要自行配置后端地址。参见该目录 `.env.example` 和 `README-public.md`。
- 自主电源托管的称呼与 Windows 环境准备：
  - **称呼自定义**：公开版代码已将硬编码个人称呼替换为配置项。部署者可在后端环境变量（或 `.env`）设置 `MIRROW_USER_NAME`（默认 `人类伙伴`）与 `MIRROW_AI_NAME`（默认 `AI`），在 `ai-chat-frontend/.env` 设置 `VITE_USER_NAME` 与 `VITE_AI_NAME`，启动/构建前按需替换为你和 AI 的名字即可。
  - **Windows 硬件与电源检查清单**：需使用支持的睡眠/休眠模式（`powercfg /a` 确认 S3 或 S4），确保 `powercfg /waketimers` / `RTCWAKE` 已启用、关闭无人参与睡眠回睡（`UNATTENDSLEEP = 0`）以免提前醒来两分钟后被系统重新拉睡、关闭可能误唤醒机器的网卡魔术包或鼠标唤醒权限，并配置无锁屏/免密登录以便唤醒后服务与界面直接恢复（详见 `windows_power_mcp/README.md` 与 `windows_power_mcp` 发布页说明）。
- Android 源码不附本机 SDK、签名、APK、模型权重或生成的 Capacitor 资源；需要部署者自行准备构建环境。两个 Android 辅助项目同样仅提供源码。
- 设备命令需要部署者配置对应设备。感知数据、语音模型和历史记录由部署者在自己的环境中产生。
- 共域公共监听器不会自动启动。其身份验证、限流和宿主访问仍须通过 `social_feed/host_ports.py` 与 `host_runtime.py` 接入；缺少接入时明确不可用，不以放行代替鉴权。

## 许可

这是混合许可分发，不可把整个包概括为纯 MIT 或可自由商用。MIRROW 自有部分适用根目录 LICENSE；音乐分析等派生代码及通用素材遵循各自许可。详见 [第三方声明](THIRD_PARTY_NOTICES.md)。

发布前执行独立源码审核与隔离合成验证；未宣称项目主人已逐文件人工验收，也未宣称完整部署、真实设备或日结生命周期已经验收。旧模块布局迁移说明见更新文档；不会自动迁移任何部署者的数据。

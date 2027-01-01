# 公开骨架架构边界

主聊天保存真实消息与附件身份。上下文组装读取各领域的事实投影，供应商适配负责实际请求；事实材料、来源、时间与输出合同分开。不会因剥离私有模块而补造其经历或回执。

Memory V2 使用真实来源构建可追溯的经历与召回；认知书是派生认识，不替代原话。公开日结包含 world、self、interest、other 四路，任务、结果和状态使用一致顺序；没有 SCP 生产或消费入口。

漫想和哨兵依赖实际注册能力与真实运行状态。事件目录、身体能力说明、工具注册及上下文按本包范围收敛。未配置的模型、设备和宿主功能保持未知或不可用，不生成成功回执。

漫想由 V3 统一规划和执行。运行库存储活动、节点、决策与投递状态，结算把已执行事实写成聊天时间线上的独立事件。主聊天、活跃日、日结与记忆分别读取适合该场景的详略和来源；聊天分享单独投递。

漫想已写成的随笔保存在运行记录里。机生活书册、书架重读和聊天分享使用同一作品身份。读后插画关联本次阅读中的作品和原句。由部署者接入的插画服务负责返回图片，漫想负责核验、保存和投影本机附件。作品保存与分享各有自己的回执。

`body_admission.py` 管理进程内前台活动与普通工作准入；它从会客领域中分离，供主聊天、共域、小红书和工坊自身使用，不包含会客执行引擎。`ui_action_messages.py` 保存通用界面动作消息，不包含淘宝工作流。

共域的业务和存储保留既有公开范围；`host_ports.py` 声明宿主合同，`host_runtime.py` 显式注入宿主。身份验证、限流和访客身份解析来自真实接入，不在公开骨架中使用默认放行。通用网络目标校验、密钥本地保护与管理端检查分别由独立模块承担。

前端只呈现保留能力；会客／留言入口明确未接入。普通图片理解与消息附件保留，图片生成及形象锚点不属于本包。Android 采集实现和应用源码与运行数据、设备密钥、构建签名分离。

整个副本与生产目录独立；无历史数据迁移、生产数据库操作或远端发布步骤。
# 候选审核修正边界

主后端默认仅本机监听和访问；远程设备由部署者显式登记，主设置接口不是公共入口。主应用统一 ASGI 边界覆盖全部 HTTP/WS，网络准入与浏览器显式 Origin 校验分别成立；CORS 共享该来源表，不代替实际准入。共域公共宿主配置在显式创建公共应用时校验，不阻断本地模块导入，原有鉴权与限流仍必须接入。

快捷邀请沿消息权威写入、回执校验、会话投影确认后才广播。所有可选路由和依赖注入均在直接启动服务器之前完成。电脑摄像头需明确设备索引；工坊模型合同仅描述公开的代码创作、文字与已有素材能力。


## 漫想桌面状态与平台私信

- Android 小组件消费 `GET /api/wander/presence` 和 `GET /api/affect/projection?widget=true`。漫想运行库提供活动、节点与计时状态，主会话回复标志来自该会话的执行锁。前端和 Android 使用同一份公开活动视觉映射。小组件只读取状态，点击后由主应用打开相应面板。
- 小红书私信由本机平台适配器核对登录账号与收件人。批次批准、人物绑定和发送状态由本地私信库保存。漫想节点使用获准来源并取得回复或读后离开的回执，继续使用原有事件库和上下文投影。

正式事件盒按活跃日和来源消息版本发布。日结从原话逐盒生成摘要，确认的续接关系和行为发生身份分别支撑跨日链路与频次。聊天通过材料路由分别读取事件、日期、原话、日记、情绪或认知书；认知消化可修订书页并刷新简版，每条路径保留自己的依据。

## 自主电源托管边界

- 核心策略、托管时间窗口、计划与睡眠/唤醒记录持久化以及 Windows 电源/一次性唤醒定时器操作封装在独立的 `windows_power_mcp` MCP 服务包；MIRROW 前端 `PowerManagementSettings` 通过后端 `/api/power-management/*` 读写规则与记录。
- `ai-chat-backend/power_manager` 为 MIRROW 宿主适配层，只桥接漫想 `EventType.POWER_SCHEDULE`、`task_scheduler` 闹钟提前唤醒约束、输入空闲/前台任务保护、哨兵 4 类苏醒触发与记忆召回，以及设置路由 `/api/power-management/*`。系统状态、硬件支持与唤醒归因均以 OS/本地库实测为准，不凭空构造成功回执。

## 阶段记忆、事件节点链与手机双光感同步边界

- Memory V2 支持双主体（人类伙伴、AI 与共同线）周/月/季/年时期状态生成、可核验基线统计与只读时期画像接口（`GET /api/cognition/profile/periods`），并以最近已完成自然周的稳定前缀注入上下文；同时通过 Schema v17 并行事件节点表维护线性续接链与原话回溯。
- 手机环境光传感与感知汇总统一对齐 6 档照度分类、前后光感与遮挡判定；Android 构建移除未使用的 HMS Health 依赖，仅保留 Google Health Connect。

## 记忆节点、开放线索与深度回忆同步边界

- Memory V2 在公开日结编排中新增整日事件节点提炼（`formal_day_nodes.py`），结合当前活跃开放线索与近期事件链尾生成并校验节点归属，同步升级本地事件节点 Schema 与续接包核验记录（公开版本继续仅包含主会话对话与本地工具来源，不包含群聊／会客／小剧场来源）。
- 上下文组装为 Memory V2 召回增加可配置的超时保护（`MIRROW_MEMORY_V2_RECALL_TIMEOUT_SECONDS`），并将 `open_loops_v2` 的注入与 Affect 共振开关解耦。
- 公开认知三书（自我／他者／世界）维持既有三路日结流程；他者书新增 `cognition.new_entities` 校验与单次建档流程，要求主名区分通用称呼且通过本机凭据形态检查（无额外内部书或外部访问通道）。
- 开放线索新增不可见副信道（`open_loops.sidecar`）与固定时间戳锚点（`记于`／`更新于`），在主聊天、漫想、提醒、守望推送及公开工坊等保留出口持久化前剥离控制标记并落库；`deep_recall` 与原文检索支持多关键词协同匹配及按说话人（`k`／`human`／`all`）筛选过往活跃日原话。
- 旧事件级 `continuation_pages` 写路径默认退场（`MIRROW_MEMORY_V2_LEGACY_CONTINUATION=0`，库内历史 `thread:` 维持只读兼容）；`formal_box_day.compile_day` 默认启用轻量整日 `day_nodes:v2`（`mode="box"` 盒级锚定）与一步直连提交（`formal_day_node_links.py`、`formal-day-nodes-direct-v1`），读取层（`episode_node_reading.py`）双格式兼容句级与盒级校验；自动召回补充多盒长线子盒重排（`event_rerank.py`）与夜间硬时段零命中放宽补查（`material_recall.py`、`context_shadow.py`、`recall_evidence.py`）。
- 日记结构化解析（`diary_structured.py`）增加受控 Markdown 转义修复；召回诊断库（`trace_store.py`、`trace_candidates.py`）压缩淘汰候选、按需读时重建 `actual_injected_text` 并建立独立持久的回复-原话绑定表（`memory_recall_turn_links`），供 `recall_original_turns.py` 跨清理周期稳定溯源。

## 模型路由隐私、入睡自动日结与公开体验同步边界

- `api_sources` 新增中转站出站脱敏开关与细则（`outbound_privacy.py`）、原声/视觉隐私媒体信任路由（`trusted_media.py`）、5 档后台智力供应链策略继承，以及漫想分阶段供应视图（`WanderRoutes`）；不引入未获公开的本机外部 CLI 登录站点或私人中转标识。
- 哨兵与约定日结新增睡眠检测自动日结（`auto_sleep_day_end.py`）：在夜间窗内结合小米手环连续睡眠与设备静默触发可撤销缓冲期，缓冲期内活跃即取消；心率感知统一收敛为小米手环单一链路，前后端及 Android 原生层移除旧 BLE 直连心率（`mobile_heart_rate` / `mobile_ble_scan`）与 HMS 健康依赖，仍严格排除私人蓝牙硬件模块。
- 日历系统新增离线节假日/传统节日/重要节气双轨同步（`calendar_manager/festivals.py`）、纪念日与连续生理期区间管理及周期提醒调度（`reminder_scheduler.py`），并保持 `"AI"` / `"人类伙伴"` / `"system"` 公开主体标识。
- 公开认知三书与工作坊新增更新对比视图（`cognitionDiff.ts` / `CognitionDiffView.tsx`）、`.svg` 作品支持、`craft` 自写单文件直交、按需 Luna 质检开关及作品打开回执（`recent_opens`）；所有面向界面与回执的称呼保持公开规范。

## 2026-12-28 公开模块同步边界

- 首次安装与主模型配置收口为 `setup_router`、`QuickSetupWizard` 与 `EmptyChatOnboarding` 导引流程：`main_model_profiles` 过滤 `.env` 占位密钥并纳入公开自定义 OpenAI 兼容站点，未配置时不再强绑定单一默认档位。
- 记忆体系与日结运维同步 Memory V3.13、`formal_box_day` / `formal_day_nodes`、时期画像与 `day_end_issue_retry` 单路重跑；认知维持自我／他者／世界三书与公开事件来源（不含 SCP 及其他未公开渠道），`session_router` 与 `message_search` 新增按日期区间检索与工坊行脱敏。
- 语音与音频感知同步原声输入与异步转写队列（`transcription_jobs`）、双耳空间语音（`binaural`）、ElevenLabs 适配、声学测读与音乐结构分析。
- 工作坊补齐公开封面预览、工单合集卡片与主聊天非阻塞确认/提示交互；Android 与桌面端同步原生网络探活路由切换回退、外部文本/图文分享接收及桌面端布局适配，公开边界继续维持零私有路由、零宿主隐私与单机独立验证。

## 2026-12-29 音乐耳蜗同步边界

- 核心依赖清单（`ai-chat-backend/requirements-core.txt`）已默认包含旋律与频谱分析所需的 `librosa` 与 `matplotlib`；旋律分析音频获取与歌曲搜索统一收口至 `music_system.provider.NetEaseProvider`（`audio_track` / `audio_url` / `search` / `song`），有 `pyncm` 时优先复用线程隔离会话与 `data/music_cookies.json`，未安装 `pyncm` 或接口不可用时自动回退公开 HTTP 搜索、详情与外链，并移除旧版 `ai-chat-backend/netease_api.py`。
- `music_cochlea/enricher.py`、`music_cochlea/cache.py`、`music_cochlea/cochlea.py` 与 `music_system/materials.py` 显式区分官方 `freeTrialInfo` 试听片段、未证伪公开外链（`is_preview=None` 时依解码时长相对歌曲总时长或 `< 60s` 兜底复判）与全曲音频（记录 `is_preview` / `melody_is_preview`、`trial_start`、`trial_end` 与 `preview_checked_at`）：试听摘要前缀始终优先于旧 `is_preview=False` 布尔标记以避免混用缓存跳过升级；支持按冷却窗口（默认 6 小时）或在重新登录后自动重试升级为全曲分析，升级失败则刷新冷却戳并回滚保留既有试听缓存。

## 2027-01-01 小红书双通道视频阅读与互动自检边界

- 新增独立的 `ai-chat-backend/xhs_video/` 包（默认关闭；持久化配置保存在 `events/xhs_browse_config.json`，本地首次读取结果缓存至 `events/xhs_video_reads.db`），通过 `routers/xhs_posts_router.py`（`GET/PUT /api/xhs-posts/video-config`）与前端 `XhsVideoReadingSection.tsx`（接入 `SettingsInteractionTab.tsx`）管理总开关、帧档位（省流 2×2 拼图 / 标准 / 精细）、最大采样时长、音轨分析及内置「点点」半屏摘要通道，按通道标识真实来源与音轨采集范围。
- `xhs_interactions/ui_selectors.py` 集中维护小红书控件选择器契约，`xhs_interactions/doctor.py` 提供只读环境依赖与实时控件树诊断 CLI；`android_device_gateway/gateway.py` 与 `xiaohongshu_adb.py` 增补 `uiautomator dump` 动画卡顿失败识别及 `--compressed` / 流式树重试，并协同 `xhs_actions/wander.py`、`chat_gallery.py`、`xiaohongshu_handler.py` 与 `xhs_profile_navigation.py` 完成内容身份去重、大图压缩分批视觉判断与视频帖楼层定位回复，仍保持仅面向本地专用机且无私密账号配置。

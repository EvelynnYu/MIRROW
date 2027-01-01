# 验证记录与限制

日期：2026-10-25。10 月 24 日的三轮独立审核问题已关闭；10 月 25 日追加 Astra High 独立审核发现的统一准入、首次启动、依赖和端口问题已修正并增加回归，发布前对新冻结源码再次独立复核。本文件记录源码检查范围，不替代完整部署验收。

## 已执行

- 前端 TypeScript 检查和 Vite 构建通过；存在构建体积提示，不视为运行验收。
- 前端公开范围合成测试 5 项通过，覆盖排除入口、无网络会客说明、设备地址和保留能力。
- 后端 947 个 Python 文件 AST 解析通过；未发现新增未定义名、缺失本地模块、排除域导入或缺失事件枚举。
- 后端 30 项纯合成测试通过，覆盖进程内准入、等待任务不丢弃、四路日结结构、事件排除、未配置共域宿主、日历未知状态、无私人关系时间线默认、邀请回执、摄像头失败不探测其他设备，以及全部主应用 WS 的网络/来源边界、日志首次初始化、端口一致、依赖声明与未配置 RVC 回退。
- 本次没有启动生产、读取私人数据库、调用真实模型／设备或推送远端。
- 私有脱敏扫描与 Gitleaks 检查私人名称、设备名称、关系时间线、MAC、常见密钥形态或未批准数据文件。发布前对最终文件及暂存清单复扫；生成目录不在发布或扫描范围内，这些结果不构成绝对无泄漏保证。

新增审核回归覆盖默认网络准入、可选共域配置、直接启动顺序、摄像头未配置、邀请持久化失败不广播、工坊公开模板与内嵌工具构造合同。身体说明已复核：摄像头接入条件更新能力目录，body_knowledge 从该目录投影，不另造重复规则。

这些是阶段记录。最终文件清单与独立审核结果以冻结后的记录为准。

本地 node_modules、dist 与 Python 缓存是验收产物，不属于源码清单，已被忽略。自动清理被执行环境策略阻止，因此目前仍可能位于候选目录中；发布时只能采用源码清单，不能整目录打包。

远端发布采用独立工作树，仅复制冻结清单及清单文件本身，再比对暂存文件逐字节一致；不从生产目录直接暂存，也不复制上述生成目录。项目主人授权审核后发布，不代表进行了人工逐文件验收。

## 尚未验证

干净环境依赖安装、后端完整启动、Web 与后端交互、真实模型供应商、完整日结生命周期、跨家共域宿主、真实设备及 Android 构建均未完成验收。静态模块解析不证明所有调用签名、持久化路径或运行分支都正确。

## 共域接入条件

已有公开 `comment/backend` 本身包含宿主边界，本次不借更新扩大公开范围。`social_feed/host_runtime.py` 需要显式配置宿主；公共 HTTP 工厂需要兼容的 `runtime.social_security_types`，公共 MCP 工具需要 `runtime.require_social_visitor_id`。未接入时明确失败，公共监听器不自动启动。部署者不能绕过这些条件直接暴露管理接口。

## 复核关注点

剥离过程中存在 AST 格式重写，文件差异较大；需要独立检查调用合同与语义。已修复确认的备用视觉客户端、音频清理、旧调度中间消息、Builder 导入及日历广播分支问题。剩余 6 项静态名称告警为受 locals() 保护的变量和字符串类型注解，未当作已确认运行故障；独立审核仍可复查。

保留历史来源兼容过滤不代表仍提供对应私有功能。JWT 的 `scp` claim 是权限范围字段，与被排除的 SCP 认知模块无关；感知应用映射中的淘宝包名也不等于淘宝执行模块。

## 2026-11-28 漫想和桌面小组件

从公开源码构建 Web、Capacitor Android 主应用与小组件测试 APK，并用新生成的本地调试签名构建小红书输入与通知辅助程序。后端回归使用临时数据库、模拟设备和模拟模型，覆盖账号切换、待审私信、未知提交不重发、图集逐页回执和小组件状态字段。发布检查看的是 Git 源码归档，构建产物留在验收目录。

本轮测试没有登录真实小红书账号或发送平台消息。Android 模拟器未能完成启动，启动器上的摆放、点击和刷新尚待真机验收。

## 2026-12-17 已发布模块同步更新

在独立公开暂存副本与干净导出目录内执行了以下静态与合成验证（未连接私人数据库、真实模型供应商、实机 Android 或推送远端）：

- 后端全量 Python 文件 AST 语法检查通过（0 错误）。
- 后端单元测试：公开范围与核心行为回归 `test_public_*.py` 76 项通过、`power_manager.test_power_manager` 11 项通过、`windows_power_mcp/tests` 22 项通过。
- Web 前端：`npm ci --ignore-scripts` 后，公开范围合成测试 `tests/public-scope.test.mjs` 5 项通过、漫想图标注册表测试 `tests/wander-display.test.mjs` 3 项通过，`tsc -b && vite build` 零错误完成生产构建；新增主题与组件样式未引入 Chrome 103 不支持选择器/函数回归。
- 隐私与范围扫描：`privacy_scan.py` 全仓扫描仅在既有 `ai-chat-frontend/tests/public-scope.test.mjs`（第 29–30、34–35 行负向断言）存在 4 处既有测试匹配，其余文件零命中；补充全仓正则扫描（私有 IP、密钥形态、宿主机路径、个人称呼、私有渠道名）零命中。

## 2026-12-19 已发布模块同步更新

在独立公开暂存副本与干净导出目录内执行了以下静态与合成验证（未连接私人数据库、真实模型供应商、真实设备、Android Gradle/模拟器或推送远端）：

- 后端全量 Python 文件 AST 语法检查通过（`ai-chat-backend` 与 `windows_power_mcp` 共 1,179 份文件，0 错误），16 项关键新/改模块与主入口导入冒烟检查通过。
- 后端单元测试：公开范围与核心行为回归 `tests/test_public_*.py` 76 项通过、`power_manager` 11 项通过、`windows_power_mcp/tests` 22 项通过（按公开正式盒 `GROUPS_MAX_TOKENS = 65536` 同步调整 `test_public_memory_v3.py` 预算断言）。
- Web 前端：`npm ci --ignore-scripts` 后，`tests/public-scope.test.mjs` 5 项通过、`tests/wander-display.test.mjs` 3 项通过，`tsc -b && vite build` 零错误完成生产构建（577 个模块，存在产物体积提示）；已同步工作坊 HTML 实时封面预览（`WorkshopGiftCard` / `WorkshopExhibit` / `WorkshopArtifactFrame` / `browserLink.ts` / `mirrorshadow.css`），样式变更中所有 `dvh` 声明均已补充对应的 `vh` 前置回退，且 `catalog.py` 残留群聊表述已清理。
- Android 原生端（`DeviceContextClassifier.java`、`MirrowRelayService.java`、`build.gradle` 与 `DeviceContextClassifierTest.java`）完成了源码差异核对与包体收敛（保持仅 Google Health Connect、不包含华为 HMS 与私用外设实现）；本轮未运行 Android Gradle 构建或真机/模拟器测试。
- 隐私与范围扫描：`privacy_scan.py` 全仓扫描仅在既有 `ai-chat-frontend/tests/public-scope.test.mjs`（第 29–30、34–35 行负向断言）存在 4 处既有测试匹配；全仓补充扫描（个人名称、宿主机路径、私有 IP、密钥形态、私有模型与供应商 ID）仅余 1 处 `package-lock.json` 依赖完整性哈希串与 2 处既有错码字面量，其余零命中。
- 上游基线（`origin/main` `8e780f2`）既有局限说明：独立只读复核同时标出了基线仓中若干未在本轮修改的既有未完备路径（如 `wander_manager/manager.py` 的 `xhs_interaction_runtime.InteractionWatcher` 缺失并由 `main.py` 捕获降级、`cognition/digestion_transport.py` 引用 `BOOK_WRITING_SOURCE`、`api_sources/source_transport.py` 引用 `google_official.access_token`、`session_manager.py` 引用 `legacy_receipt_keys` 及前端 5 条未对应后端的路由调用）；本轮保持既有发布范围边界，未改动这些基线模块。

## 2026-12-20 前端时光手记与事件行排版修复

在独立公开暂存副本与干净导出目录内执行了以下前端验证与全仓扫描（本轮仅更新 Web 前端文件，未连接真实后端或运行 Android Gradle）：

- Web 前端：`npm ci --ignore-scripts` 后，`tests/public-scope.test.mjs` 5 项通过、`tests/wander-display.test.mjs` 3 项通过，`tsc -b && vite build` 零错误完成生产构建（579 个模块，存在产物体积提示）；已同步人物画像内的「时光手记」多周期阅读器（`PeriodArchiveReader` / `CognitionProfile` / `CognitionPage` / `CognitionReading.css` / `cognitionApi.ts`，使用公开 `'human'`/`'k'` 主体与 `'人类伙伴'`/`'AI'` 文案）及事件行排版与样式修复（`LoungeEventCard.css`、`mirrorshadow.css`），样式变更所有新增 `dvh` 均附带前置 `vh` 回退并排除私有页面/选择器。
- 隐私与增量扫描：`privacy_scan.py` 全仓扫描仅在既有 `ai-chat-frontend/tests/public-scope.test.mjs`（第 29–30、34–35 行负向断言）存在 4 处既有测试匹配；针对 `origin/main..HEAD` 新增 1,491 行的补充扫描（个人称呼、私有选择器、缺失 `.webp` 引用、宿主机路径、私有 IP、密钥形态与无 `vh` 回退的 `dvh`）全部零命中。

## 2026-12-23 记忆体系同步更新

在独立公开暂存副本与干净导出目录内执行了以下静态、合成验证与全仓扫描（本轮未修改 Web 前端或 Android 原生源码，未连接私人数据库、真实模型供应商、实机设备或推送远端）：

- 同步范围与边界：同步 `memory_v2` 记忆库与整日事件节点直连链（`formal_day_nodes.py`、`formal_day_node_links.py`、默认退场旧续接写入并保持历史只读兼容）、诊断库瘦身与持久回复绑定（`trace_store.py`、`trace_candidates.py`、`recall_original_turns.py`）、日记结构化受控转义修复（`diary_structured.py`）、多盒长线子盒重排与夜间硬时段补查（`event_rerank.py`、`material_recall.py`、`context_shadow.py`、`recall_evidence.py`）、`cognition` 认知三书单次消化与新人物校验/建档（`cognition/new_entities.py`）、`open_loops` 开放线索不可见副信道（`open_loops/sidecar.py`）与时间锚点、公开主动表达/结算出口、上下文召回超时保护与 `deep_recall` 多关键词/按说话人检索；已剥离群聊/会客/小剧场/SCP/淘宝/千问/衣柜/私密供应商及尚未公开纳入的自动入睡闭日判定，`MemoryV2Store.initialise` 补充自动建父目录以修复全新安装创建 `events/` 目录失败问题，`tests/test_public_memory_v3.py` 补充整日事件节点、日记转义修复与持久回复绑定回归断言。
- 后端静态检查与冒烟验证：`ai-chat-backend` 与 `windows_power_mcp` 共 1,183 份 Python 文件 AST 解析通过（0 错误）；关键新/改模块导入及核心逻辑功能冒烟验证通过。
- 后端单元测试（独立导出目录 `git -c core.autocrlf=false archive`）：`tests/test_public_*.py` 77 项通过（`pytest` 85 项/37 子测试全部通过）、`power_manager`（隔离根路径优先 `sys.path`）11 项通过、`windows_power_mcp/tests` 22 项通过。
- Web 前端：`tests/public-scope.test.mjs` 5 项通过；本轮未修改前端源码，未重复执行 `npm ci` 与生产构建。
- 隐私与增量扫描：`privacy_scan.py` 全仓扫描仅在既有 `ai-chat-frontend/tests/public-scope.test.mjs`（第 29–30、34–35 行负向断言）存在 4 处既有测试匹配；针对 `origin/main..HEAD` 全部新增行与改动/新增文件的补充正则扫描（个人称呼、私有模块标识符、供应商 ID、宿主机路径、私有 IP、密钥形态与除外模块示例）全部零命中。

## 2026-12-23 记忆召回与开放线索增量补丁

在独立公开暂存副本与干净导出目录内针对新增 11 份后端补丁（`open_loops/{day_review,sidecar,manager,presentation}.py`、`behavior_scheduler/open_loop_tool.py`、`memory_v2/{continuation_content,material_recall,event_rerank,multi_source_recall,recall_ranking,recall}.py`）完成脱敏与以下验证（未修改前端，未连接私人数据库或真实模型供应商）：

- 后端静态与冒烟验证：`ai-chat-backend` 与 `windows_power_mcp` 共 1,183 份 Python 文件 AST 解析通过（0 错误）；11 份补丁文件模块导入、公开主客体称呼与符号冒烟验证通过。
- 后端单元测试（独立导出目录 `git -c core.autocrlf=false archive`）：`tests/test_public_*.py` 77 项通过（`pytest` 85 项/37 子测试全部通过）、`power_manager`（隔离根路径优先）11 项通过、`windows_power_mcp/tests` 22 项通过。
- Web 前端：`tests/public-scope.test.mjs` 5 项通过；未修改前端文件。
- 隐私与增量扫描：`privacy_scan.py` 全仓仅保留基线 `ai-chat-frontend/tests/public-scope.test.mjs`（第 29–30、34–35 行负向断言）4 处既有匹配；`origin/main..HEAD` 全部新增行敏感词与私用模块扫描零命中。

## 2026-12-23 记忆召回准入与事件节点读路径补丁

在独立公开暂存副本与干净导出目录内针对新增 7 份 `memory_v2` 后端补丁（`episode_node_reading.py`、`event_rerank.py`、`recall_context.py`、`multi_source_recall.py`、`recall_admission.py`、`recall_ranking.py`、`recall.py`）完成逐行核查与脱敏（内联本地紧凑展示映射并清理个人称呼与除外领域标签）并执行以下验证（未修改前端，未连接私人数据库或真实模型供应商）：

- 后端静态检查：`ai-chat-backend` 与 `windows_power_mcp` 共 1,183 份 Python 文件 AST 解析通过（0 错误），跨模块局部符号与模块导入校验通过。
- 后端单元测试（独立导出目录 `git -c core.autocrlf=false archive`）：`tests/test_public_*.py` 77 项通过（`pytest` 85 项/37 子测试全部通过）、`power_manager`（隔离根路径优先）11 项通过、`windows_power_mcp/tests` 22 项通过。
- Web 前端：`tests/public-scope.test.mjs` 5 项通过；未修改前端文件。
- 隐私与增量扫描：`privacy_scan.py` 全仓仅保留基线 `ai-chat-frontend/tests/public-scope.test.mjs`（第 29–30、34–35 行负向断言）4 处既有匹配；`origin/main..HEAD` 全部新增行敏感词与私用模块扫描零命中。

## 2026-12-25 全面公开模块同步更新

在独立公开暂存副本与干净导出目录内（基线 `5134b00a02378c0d8a37c2e2e15fcf82cf716c60`）执行以下静态、单元测试、构建与扫描验证（未连接私人数据库、真实模型供应商、真实设备、Android Gradle 或推送远端）：

- 同步范围与边界：同步已公开后端模块与对应前端、Android 近期更新（涵盖 `memory_v2` 记忆库与压缩、`cognition` 三书单次消化契约 `three-book-digestion-v1` 与人物名称映射、`wander_manager`、`api_sources` 出站脱敏——已覆盖 `sk-`/`AIza`/`ya29.`/`1//`/`ghp_`/`github_pat_` 及扩展键值凭据与 `&` 边界——与可信媒体设置、`auto_sleep_day_end`、`power_manager`、`windows_power_mcp`、`cedartoy`、`calendar_manager`、`context_builder`、`workshop`、`behavior_scheduler`、Web 前端视图/组件与样式、`AndroidManifest.xml` / `MirrowRelayService.java` / `MobileToolPlugin.java` 及 `docs/ARCHITECTURE_BASELINE.md`）；持续排除 SCP、米拉宝典、深夜模式、私用外设工具、生图预设/锚点/画风实验台、跨家会客与群聊、小剧场、淘宝、千问、连环画/心理空间、本地开发站、私密中继标识以及华为 HMS 与旧直连 BLE 心率遥测，并移除 `windows_power_mcp/web_ui.py`、对应 `--ui` 入口与说明，以及 `TARGET_QQ`/`target_qq` 死代码与 `android/build.gradle` 未使用的华为依赖仓声明。
- 后端单元测试（`python -B`，`pytest -p no:cacheprovider`）：
  - `unittest discover -s tests -p "test_public_*.py" -v`：82 项全部通过（3.032s）。
  - `pytest -p no:cacheprovider -v tests/`：90 项通过，37 个子测试全部通过（5.10s；含新增 `tests/test_public_202612_sync.py` 5 项测试）。
  - `unittest discover -s windows_power_mcp/tests -v`（于仓库根目录执行）：20 项全部通过（1.192s）。
- Web 前端（`ai-chat-frontend` 内 `npm ci --ignore-scripts` 安装 414 个依赖包）：
  - `node --test tests/*.test.mjs`：4 份测试文件共 13 项全部通过（2331.66ms）。
  - `npx tsc -b`：0 错误退出。
  - `npx vite build`：0 错误完成生产构建（587 个模块，730ms；存在默认包体积提示）。
- Android 端：完成 `AndroidManifest.xml`、`MirrowRelayService.java` 与 `MobileToolPlugin.java` 源码差异核对（收敛为小米手环与公开传感器/辅助工具，不包含 HMS 与直连 BLE 心率）；本轮未运行 Android Gradle 构建或真机验证。
- 隐私与增量扫描：
  - `privacy_scan.py` 全仓扫描仅保留既有 `ai-chat-frontend/tests/public-scope.test.mjs`（第 29–30、34–35 行负向断言）4 处既有匹配，其余文件零命中。
  - `origin/main..HEAD` 增量扫描：排除模块标识符仅在 `test_public_202612_sync.py` / `test_public_scope.py` 的负向断言与 `docs/ARCHITECTURE_BASELINE.md` 对已移除旧心率链路的说明中出现；`ai-chat-frontend/src` 新增 `dvh` 无缺失前置 `vh` 回退（`CalendarPanel.css` 均附带前置 `vh`）。

## 2026-12-28 公开模块全面同步更新

在独立公开副本（基线 `3ba76d67a36644fdfd66da26178854aa46b55cd9`）与 `git archive` 导出的隔离验收目录中执行了以下静态检查、单元测试、TypeScript 类型检查、Web 生产构建与全量增量扫描（未连接私人数据库、真实模型供应商、真实设备、Android Gradle 构建或推送远端）：

- 同步范围与边界：
  - 首次安装与文档：`README.md`、`install-and-start.bat`、`start-mirrow.sh`、`ai-chat-backend/requirements-core.txt`（补齐主入口、认知书、语音/音频、电源与跨平台必需核心启动依赖）与 `requirements.txt`、`ai-chat-backend/setup_wizard.py`、`routers/setup_router.py`、`main_model_profiles.py`（占位密钥过滤与公开自定义 OpenAI 兼容站点）、`QuickSetupWizard` / `EmptyChatOnboarding` / `MainModelQuickBadge` / `SetupModulesHub` 与 `docs/ARCHITECTURE_BASELINE.md`。
  - 记忆体系与认知三书：Memory V3.13、`formal_box_day` / `formal_day_nodes`、`dated_day_fallback.py`、`habit_evolution.py`、`multi_question_recall.py`、`day_end_issue_retry.py`、`cognition` 维持 `self` / `other` / `world` 三书（不含 SCP 频道）、`session_router.py` 与 `message_search.py` 按日期区间检索及工坊隐私行脱敏；移除 `memory_v2/context_shadow.py` 与 `event_chronicle.py` 中残留的未公开渠道导入及过滤条目。
  - 漫想、工作坊、语音与音乐：`wander_manager`、`context_builder`、`silicon_perception/sentinel.py`、`behavior_scheduler`（`cloud_music_tool.py` 增加跨平台 `win32*` 可选导入守卫，`recall_original.py`、`bookshelf_search.py` 与 `wander_event_projection.py` 展示标签统一为 `'AI'`）、`workshop`（公开封面预览、工单合集卡片、`artifact_storage.py`、`main_brain_craft.py`、`craft_html_tool.py`、`privacy.py`）、`voice_manager`（原生音频输入、`transcription_jobs` 异步转写、`binaural.py` 双耳空间语音、`acoustic_card.py`、`elevenlabs_tts.py`）与 `music_cochlea/structure_analyzer.py`。
  - 移动端网络、桌面分享与 Web 界面：原生网络探活与 LAN / Tailscale 切换回退（`AutoRoutePolicy.java`、`autoRoutePolicy.ts`、`config.ts`）、外部图文分享接收与开屏旁路标志（`IncomingSharePolicy.java`、`incomingShare.ts`、`launchOverlayBypass.ts`），以及主聊天轻量确认弹窗、模型路由与主题样式调整（`MessageSearchPanel`、`App.css` 及全部新增 `dvh` 声明均附带 `vh` 前置回退，保留纯 CSS `MirrorLaunchOverlay` 与 `darkMode`，继续排除所有私用与黑名单模块）。
- 后端静态与隔离单元测试（`PYTHONDONTWRITEBYTECODE=1 python -B`、`pytest -p no:cacheprovider`）：
  - 全量 Python AST 语法解析（`1,219` 份 `.py` 文件）：0 错误。
  - `pytest -p no:cacheprovider -q --tb=short ai-chat-backend/tests windows_power_mcp/tests`：`204 passed, 43 subtests passed`（0 failed，0 skipped）。
- Web 前端与 Android 核对（隔离目录 `ai-chat-frontend` 执行 `npm ci --ignore-scripts` 安装 414 个依赖包）：
  - `node --test tests/*.test.mjs`：26 项全部通过（含 `public-scope.test.mjs`、`backend-platform.test.mjs`、`mobile-route-stability.test.mjs`、`workshop-event-group-card.test.mjs`、`wander-display.test.mjs` 等）。
  - `npx tsc -b`：0 错误退出；`npx vite build`：0 错误完成生产构建（601 个模块，存在默认 chunk 体积提示）。
  - Android 源码（`AndroidManifest.xml`、网络路由与分享接收 Java 类）已完成差异与范围核对；本轮未执行 Android Gradle 构建或真机验证。
- 隐私与增量扫描：针对 `3ba76d67a36644fdfd66da26178854aa46b55cd9..HEAD` 全部新增源码变更执行正则扫描，PII、SCP、未公开模块标识与宿主机路径均零泄漏（`workshop/privacy.py` 仅保留对既有历史记录的兼容脱敏匹配，对外输出统一为 `'AI 的保密工单'`）。
- 首次安装脚本加固：将 `install-and-start.bat` 内 `where`、`.venv` 创建、`pip install` 与 `npm install` 错误码检查统一改为即时 `if errorlevel 1`（避免 Windows 未开启延迟变量展开导致 `!NPM_RC!` 误判及括号块内 `%ERRORLEVEL%` 读取旧值），将 `install-and-start.bat`、`start-mirrow.sh` 与 `README.md` 环境要求统一更新为 Python 3.11+、Node.js 22.12+，并在 Git 索引为 `start-mirrow.sh` 赋予 `100755` 可执行权限同时明确说明 `bash start-mirrow.sh` 启动方式；随后已重生成 `docs/SOURCE_MANIFEST.json` 并按最新提交重建干净下载验证目录。
- 实测与依赖复核增补（基线 `c87b64630704c334037ac929f95626861d4866c1`）：
  - `silicon_perception/collection/raw_input_origin.py` 改为仅在 `_windows_available()` 为真且存在 `ctypes.WINFUNCTYPE` 时构建 `_WNDPROC`（非 Windows 下置 `None` 并安全返回不可用），`_create_message_window()` 同步保护 `_WNDPROC` 判空；`topic_end_maintenance.py` 补回 `import asyncio`。
  - `ai-chat-backend/requirements-core.txt` 恢复默认全核心功能依赖，补入 `sentence-transformers>=2.2.0`、`scikit-learn>=1.3.0`、`faiss-cpu>=1.7.0` 与 `lunar-python>=1.5.0`（保留 `numpy>=1.24.0`），并将硬件、本地麦/声纹、Playwright 与 Windows 媒体控制留在按需选装清单 `requirements.txt`；同步更新 `install-and-start.bat`、`start-mirrow.sh`、`README.md` 与 `QuickSetupWizard.tsx` 的安装范围提示，并在 `tests/test_public_202612_sync.py` 增补非 Windows 导入、30 天日记补全与依赖契约测试。
  - 在隔离目录重跑全量 `1,219` 份 Python AST 解析（0 错误）、子进程模拟 Linux 导入与 30 天日记补全、隔离 `pytest`（`207 passed, 43 subtests passed`）、`node --test tests/*.test.mjs`（26 项全通）、`npx tsc -b`（0 错误）与 `npx vite build`（601 个模块），随后重生成 `docs/SOURCE_MANIFEST.json` 并重建下载验证目录。
- 全新安装体验一站式补强（基线 `1d4a6521eac9a7d2f6b35165e2ba78cc3823a2cc`）：
  - 前端移除未使用的废弃粒子包 `react-tsparticles`、`tsparticles` 与 `tsparticles-engine` 并重生成 `ai-chat-frontend/package-lock.json`；在隔离副本执行不带 `--ignore-scripts` 的真实 `npm install`（安装 360 个包，0 报错），随后 `node --test tests/*.test.mjs`（26 项全通）、`npx tsc -b`（0 错误）与 `npx vite build`（601 个模块）全部通过。
  - 新增 `EventChronicleDB.get_earliest_activity_date()`，调整 `topic_end_maintenance.backfill_missing_diaries()` 以真实最早对话/日记日期为边界（空库与当日首次部署均跳过不生成历史占位日记，同时保留既有多日历史补全上限 `max_days=30`）。
  - 新增 `ai-chat-backend/semantic_memory_setup.py` 并联动 `vector_embedder.py`（本地缺失 `all-MiniLM-L6-v2` 时优先回退共享 `BAAI/bge-small-zh-v1.5` 快照并支持 `reset_global_embedder()` 热生效）、`setup_wizard.py`、`routers/setup_router.py`（`/api/setup/semantic-memory/status` 与 `/api/setup/semantic-memory/setup`）、`QuickSetupWizard.tsx` 与 `SetupModulesHub.tsx`：提供一键下载 `BAAI/bge-small-zh-v1.5`（支持 `auto` / `hf-mirror` / `official` 选源）、离线向量验证、`.env` + `memory_v2.db` 原子写入与失败重试。
  - 新增 `scripts/launch_verify.py` 并在 `start-mirrow.sh`（同步实现 Linux 无 NVIDIA 显卡时先装 CPU 版 PyTorch 避开数 GB CUDA 依赖，`exec` 保持进程跟踪与纯 LF/100755 权限）与 `install-and-start.bat` 中接入端口占用检查、实进程存活校验与 MIRROW HTTP 身份匹配；全量 `1,221` 份 `.py` AST 解析 `0` 错、Git Bash `bash -n start-mirrow.sh` 通过、隔离 `pytest` `210 passed, 43 subtests passed`（含新增边界/语义/启动校验单测）。
- 云端独立验收四项问题修复与终验（基线 `1d4a6521eac9a7d2f6b35165e2ba78cc3823a2cc`）：
  - 前端依赖安全升级：执行无 `--force` 的 `npm audit fix` 并显式同步 `@capacitor/cli@8.7.2`，锁文件升级至 `vite@8.4.6`、`@capacitor/android@8.7.2`、`@capacitor/core@8.7.2`、`@capacitor/cli@8.7.2`；在隔离副本完整 `npm install`（安装 364 包、共审计 365 包）后，`npm audit --omit=dev` 输出 `0` 漏洞，`npm audit --audit-level=critical` 退出码 `0`（仅开发/构建链 `devDependencies` 含 3 项 non-critical：`brace-expansion`、`glob`、`minimatch`），随后 `node --test tests/*.test.mjs`（26 项全通）、`npx tsc -b`（退出码 `0`）与 `npx vite build`（601 个模块）全部通过。
  - 代理兼容增强：`requirements-core.txt` 与 `requirements.txt` 将 `httpx>=0.25.0` 升级为 `httpx[socks]>=0.25.0`；`semantic_memory_setup.py` 新增 `format_download_error_message()`，缺失 `socksio` 时返回明确中文排查与安装提示。
  - 离线启动收敛与已验证语义收据：`vector_embedder.py` 在导入 `SentenceTransformer` 前强制设置 `HF_HUB_OFFLINE=1` / `TRANSFORMERS_OFFLINE=1`（允许 `local_only=True` 与 `local_files_only=True` 兼容老签名），`get_global_embedder()` 默认 `local_only=True` 杜绝启动隐式下载；`semantic_memory_setup.py` 增加复用既有全局 HuggingFace `BAAI/bge-small-zh-v1.5` 缓存避免重复占盘、精简模型下载过滤冗余权重（仅保留必要推理权重文件）、并绑定 `.semantic_memory_verified.json` 校验收据、在线 `context_shadow` 状态与 `memory_v2.db` 存在性后才判定 `ready`。
  - 默认本机安全绑定：`vite.config.ts`、`start-mirrow.sh` 与 `scripts/launch_verify.py` 默认将前端监听与回环探针收敛为 `127.0.0.1`（可通过 `MIRROW_FRONTEND_HOST=0.0.0.0` 显式放开局域网访问），同步更新 `README.md` 端口与局域网环境变量说明。
  - 终验复跑：隔离导出的最新代码树完成 `1,221` 份 `.py` AST 解析 `0` 错、Git Bash `bash -n start-mirrow.sh` 通过、隔离 `pytest` `211 passed, 43 subtests passed`；公开源码范围已由隔离副本重建下载验证目录等待最终只读抽检，尚未推送远端，亦未在云端 Linux 环境重跑实机全量安装与对话。

## 2026-12-29 音乐耳蜗端对端同步更新

- 基线提交：`e96a1db2be8bb292db5eb7c653a21ed78c9dbf87`
- 同步范围与脱敏：
  - 移除退役旧模块 `ai-chat-backend/netease_api.py`，同步清理 `THIRD_PARTY_NOTICES.md`、`ai-chat-backend/requirements.txt` 注释并更新 `docs/ARCHITECTURE_BASELINE.md`；将旋律/频谱分析依赖 `librosa>=0.10.0` 与 `matplotlib>=3.7.0` 纳入默认 `ai-chat-backend/requirements-core.txt`，并在 `README.md` 明确未装 `pyncm` 时默认自动回退公开接口，如需扫码登录、歌单管理或区分 `freeTrialInfo` 试听与 VIP 全曲音频可从 `https://github.com/lmc2007/pyncmfork` 固定提交 `cd2c4e52a76a02259d322c8bbd56d050510fdd88` 按需单独安装 `pyncm 1.8.1`（不打包进本仓）。
  - `ai-chat-backend/music_system/provider.py` 同步线程隔离 `MUSIC_U` 会话音频流获取（`audio_track()` / `audio_url()`）、匿名隔离会话初始化复用标记（`_anon_inited`）、完整无 `pyncm` 公开 HTTP 回退（`_public_search()` / `_public_song()` / `_public_audio_track()`，支持直读 `data/music_cookies.json` 传递 `MUSIC_U`）与最近登录时间戳 `_last_login_at`；`_public_audio_track()` 不再假设外链必为全曲而返回 `is_preview=None`，并保留公开人设措辞（`"AI"`）。
  - `ai-chat-backend/music_cochlea/enricher.py`、`ai-chat-backend/music_cochlea/cache.py`、`ai-chat-backend/music_cochlea/cochlea.py` 与 `ai-chat-backend/music_system/materials.py` 将搜索、歌词与音频地址解析迁移至 `NetEaseProvider` / 公开 HTTP 回退；对 `is_preview=None` 的公开外链按解码时长与歌曲总时长比例（或无总时长时 `< 60s`）复判是否试听片段；确立试听摘要前缀优先于 stale `is_preview=False` / `melody_is_preview=0` 的混用规则，配合 `preview_checked_at` 实现 6 小时冷却或新登录后自动升级全曲分析（耳蜗保留公开版 `body_admission` 与 `"AI"` / `"人类伙伴"` 规范）。
  - `ai-chat-backend/behavior_scheduler/cloud_music_tool.py` 移除 `netease_api` 依赖改调 `get_service().provider.search()`，并保留非 Windows 下 `win32gui` 缺失保护与既有公开称呼规范。
  - `ai-chat-backend/tests/test_public_202612_sync.py` 增补 `Public202612MusicSyncTests`，覆盖隔离 Cookie / 匿名试听 / 公开外链回退、试听缓存复用升级及失败回滚、`materials.prepare` 透传、`netease_api` 彻底移除契约、全量禁用 `pyncm` 下的搜索/详情/外链/歌词公开回退、`materials` 与 `MusicCochlea` 冷却升级与历史试听兼容契约、公开外链试听兜底及混用记录不跳过升级，以及 `requirements-core.txt` / `README.md` 依赖文档契约。
- 隔离验收结果：
  - 导出沙箱全量 `1,220` 份 `.py` 文件 AST 解析 `0` 错误；子进程模拟同时禁用 `win32gui`/`win32con`/`win32process` 与 `pyncm` 下的跨平台/无外部客户端模块导入通过。
  - 隔离 `pytest`（`ai-chat-backend/tests` 与 `windows_power_mcp/tests`）实测 `218 passed, 5 warnings`；主仓音乐契约专项 `56 passed`；前端 `node --test tests/public-scope.test.mjs` 实测 `5 pass, 0 fail`。
  - 本轮为离线单测与静态一致性质检，未执行真实网易云外网音频获取、真实一键脚本重装或 Android 真机端到端播放验证，尚未推送远端。

## 2027-01-01 小红书双通道视频阅读与互动自检同步更新

- 基线提交：`cade46dd8509731b404d06bc489ad0957e51a864`
- 同步范围与脱敏：
  - 新增独立的 `ai-chat-backend/xhs_video/`（`__init__.py`、`config.py`、`diandian.py`、`extractor.py`、`reader.py`、`store.py`）、`ai-chat-backend/xhs_interactions/doctor.py` 与 `ui_selectors.py`、前端 `ai-chat-frontend/src/components/XhsVideoReadingSection.tsx`，以及离线回归套件 `ai-chat-backend/tests/test_public_202701_xhs_sync.py`；同步 `README.md` 与 `docs/ARCHITECTURE_BASELINE.md`。
  - 精确更新已公开模块：`xhs_interactions/{native,post_navigation}.py`（选择器契约、`scaled_swipe`、`commentLayout` 触发条与旋转提示词兼容、`回复 翻译` 动作节点与视频帖楼层定位）、`xhs_actions/{chat,chat_plan,chat_gallery,wander}.py`（允许 `reconcile`、`chat_gallery` 大图压缩与分批视觉、结构化失败脱敏日志、`wander.read_node` 内容键去重及 `ReplyStopped` 结构化失败返回）、`wander_manager/{xiaohongshu_adb,xiaohongshu_handler,xhs_readable_post,xhs_profile_navigation,xhs_request,xhs_gallery_review,capability_catalog}.py`、`android_device_gateway/gateway.py`（仅同步 `is_ui_dump_failed` 与 `--compressed` / 流式树重试，不含未公开淘宝/外卖实现）、`routers/xhs_posts_router.py`（`GET/PUT /api/xhs-posts/video-config`）、`behavior_scheduler/social_receipts.py`（保留公开 `browse` 视频阅读字段，不含未公开留言板）、`ai-chat-frontend/src/components/SettingsInteractionTab.tsx`（仅接入 `XhsVideoReadingSection`，完整保留既有公开漫想/哨兵/听歌外放/刷手机设置），并同步更新 `tests/test_public_xhs_direct_messages.py` 对 `submitted_unverified` 结构化 `FAILED` 返回的断言。
  - 全量移除个人账号与私用标识（恢复 `profile_target='human'`、`human_account_name`、`human_verified`、`is_human_profile` 与 `'AI'` / `'人类伙伴'` 措辞），剥离未公开域导入、私用通道错误码及测试中的个人账号/数字 ID，保留既有行尾规范与 `start-mirrow.sh` 权限。
  - 审核复现收尾：补充主页视频阅读仅在明确识别到另一位作者时中止（未识别到作者名时不误拦，沿用 `normalized()` 比较）及双通道部分缓存仅补跑失败通道并保留已成功渠道材料，对应增补 `2` 项离线回归；无 FFmpeg 时的录屏降级截屏与 720×1600 其余未缩放滑动坐标兼容项留待后续迭代，不阻塞本轮发布。
- 隔离沙箱验收结果（于独立隔离导出目录及提交前只读环境内以 `PYTHONDONTWRITEBYTECODE=1 python -B` 执行）：
  - 全量 Python AST 语法解析（`1,229` 份 `.py` 文件）：`0` 错误；模拟非 Windows 平台导入 `23` 项小红书与网关相关模块通过。
  - 全量后端 `pytest -p no:cacheprovider`（`ai-chat-backend/tests` + `windows_power_mcp/tests`）：`230 passed, 5 warnings, 43 subtests passed`（`0` 失败、`0` 跳过）。
  - Web 前端：`npm ci --ignore-scripts`（安装 364 包）后，`node --test tests/*.test.mjs` `26 pass, 0 fail`，`npx tsc -b` 退出码 `0`，`npx vite build` 零错误完成生产构建（`602` 个模块，存在默认体积提示）；无依赖副本内 `node --test tests/public-scope.test.mjs` `5 pass, 0 fail`。
  - 本轮未连接真实 Android 手机、小红书账号或桌面/移动端实机端到端调试，亦未执行远端推送。


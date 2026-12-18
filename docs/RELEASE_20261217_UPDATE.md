# MIRROW 2026-12-17 已发布模块同步更新

本次从私有工作区建立独立脱敏副本并同步此前已公开模块的近期迭代，未包含私人数据、Git 私有历史或未公开模块。

## 更新范围

### 1. Web 前端「琉璃镜」界面与交互
- 更新 `src/theme/*`、`src/App.tsx`、`src/App.css`、`src/components/MessageRow.tsx`、`src/components/MobileHubMenu.tsx` 及各页面样式：
  - 新增统一线性 SVG 图标集（`MirrorIcon`）与消息悬浮操作胶囊（编辑、收藏、记忆召回、语音朗读、赞/踩反馈、撤回、删除），通过 Portal 挂载并带越界避让与键盘/滚动关闭监听。
  - 更新主大脑/表达路由配置面板、监控台用量与上下文诊断视图，使用纯 CSS 渐变/SVG 图标与系统衬线字体回退栈（无新增私有字体与个人图片素材）。
  - 保留公开版局部深浅色外观切换（`darkMode` + `.night-mode` + `night-mode.css`）。
  - 新增未完成回合恢复（`useRestoredChatTurn`）、安全回复重新生成、消息来源折叠标签（`MessageSourceFrame`）以及通用设置中的「图片保留轮数」配置。

### 2. 模型来源治理（`api_sources`）
- 同步通用渠道与模型治理模块（`google_official.py`、`official_openai.py`、`persona_expression.py`、`module_usage.py`、`source_transport.py`、`credentials.py`、`openai_main.py` 等）。
- 仅开放通用直连与标准兼容协议（`openai-chat`、`openai-responses`、`gemini-native`），排除未公开中转与内部专用渠道，并移除未被引用的历史预设脚本 `presets.py`。

### 3. 已公开模块增量能力
- **语音链路（`voice_manager` / 前端语音组件）**：新增用户语音异步转写状态追踪（`UserVoiceMessage.tsx`）、语音重试按钮样式及后端 TTS/转写整理逻辑。
- **小红书行动与交互（`xhs_actions`、`xhs_interactions`、`xhs_publish`）**：同步回复停止原因回执、私信上下文归档与相关卡片整理。
- **电源托管与游戏展示**：同步 `power_manager`、`windows_power_mcp` 与小游戏结局展示标签（`delve`、`burger`、`garden_cat`）。
- **Android 中继（`android/`）**：`MirrowRelayService.java` 将蓝牙心率读取移至独立后台线程并用并发锁保护；补充 `ACCESS_NETWORK_STATE` 权限并整理 `backup_rules.xml`。

## 明确排除范围

- 严格排除仅供私用的三类模块（亲密手册、服务端深夜模式、物理外设联动）。
- 排除尚未公开发布或超出本次同步清单的模块：独立书柜视图、生理期记录、多摄像头来源配置、独立生图链路与角色锚点、剧场、漫剧、心灵分析、外部消费/社交扩展及跨房间联机实现。

## 本地验收摘要

详情见 [验证记录与限制](VERIFICATION.md)。本次在独立暂存目录中执行了后端 AST 与单元测试、前端公开范围测试与生产构建，以及全仓敏感词/密钥/路径/私有渠道正则扫描，并另由独立只读审核流程对 `git archive` 干净导出目录复核。

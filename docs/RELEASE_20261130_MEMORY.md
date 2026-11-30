# MIRROW记忆库 Memory V3.1版本

与 11 月 28 日公开版相比，本次更新覆盖日结、记忆读取、认知书及相应前端。V3.1 是对外版本名，安装目录和现有接口继续使用 `memory_v2` 和 `/api/memory-v2`。

## 按功能核对

| 环节 | 公开版行为 |
| --- | --- |
| 白天与日结 | 保留原消息；白天已关闭的盒可先产生草稿。闭日后重新读该活跃日的原话，按事情归组。同一条消息可按原文片段分给不同的盒，不相邻的进展也可归到一起。 |
| 摘要与发布 | 每批输入完整事件盒的原话，生成摘要、参与者、引述与行为证据。核对原文位置与来源版本后，整批正式盒一起保存。恢复会校验请求身份，已返回的匹配批次可复用；发送结果不明时保留检查点供核查。 |
| 存储与关联 | 原话及附件、事件盒、按日期写成的第一人称日记、情绪变化各保留自己的记录。事件盒分别记录事情与讲述的时间。跨日候选经过续接核对才写入事件链。 |
| 频次 | 有来源的行为记录按发生身份去重，并分别返回发生天数、可核实的发生次数。回忆、计划与身份不明的记录保留原有性质。现有证据的覆盖范围决定可以回答到哪一步。 |
| 日记与认知 | 日记依据当天材料书写。世界书、自我书（含兴趣）、他者书分别消化材料并留存修订依据，简版供后续上下文读取。事实、当时的情绪、当前形成的理解可分别核查。 |
| 聊天与工具 | 普通聊天先按问题选材料，再排序、核对来源、去重并按预算投影；主动深查可明确指定按日、原话、认知等入口。记忆库、当日事件盒、认知书与召回检查界面一起更新。 |

按日紧凑读取会在摘要与分隔开销合计不超过约 1,800 字符时展开所有摘要，超过时先列标题。全局聊天召回有独立预算。启用本地语义索引时，事件基础排序组合语义与词面信号（75% 和 25%）；词面覆盖结合检索词和字组（58% 和 42%）。日期、命中原句和题名等会调整最终顺序。0.55、0.20、0.40 出现在不同判据，不能用一个门槛解释所有入选结果。语义未就绪或意图不清时，按可用材料回退。

## 在自己的电脑上启用

先按[部署说明](DEPLOYMENT.md)安装依赖并配置主会话与人格。在设置里的模型来源中，给日记、`memory_encoding` 与 `cognition_maintenance` 配置可用来源；后两项需要模型能按提示返回完整 JSON。续接复审和认知简版复核沿用各自的模型节点。未配置的节点会显示未就绪或保留待核查记录。首次产生新摘要和认知书会调用自己配置的模型。

进入 `ai-chat-backend`，以下 PowerShell 示例适用于独立新安装。两个日期是选择启用新格式的首个活跃日。既有部署应填写固定日期并继续使用原来的数据库路径。不要在每次启动时重新计算切换日。

```powershell
$env:MIRROW_MEMORY_V2_DBS = Join-Path (Get-Location) 'events/memory_v2.db'
$env:MIRROW_MEMORY_V2_ONLINE_INGEST = '1'
$env:MIRROW_MEMORY_V2_CONTEXT_MODE = 'enabled'
$cutover = Get-Date -Format 'yyyy-MM-dd'
$env:MIRROW_MEMORY_V2_SCENE_START_DATE = $cutover
$env:MIRROW_MEMORY_V2_FORMAL_BOX_START_DATE = $cutover
python -c "import os; from memory_v2.store import MemoryV2Store; MemoryV2Store(os.environ['MIRROW_MEMORY_V2_DBS'])"
python main.py
```

权威聊天库默认在本机 `events/event_chronicle.db`，首次启动会创建。主动写入目前要求一个记忆库。环境变量需在启动后端的同一环境中设置。只想观察召回时，可将上下文模式设为 `shadow`。切换日前的记录沿用原读取路径；此配置不要求重跑全部历史。

要使用语义排序，请自行准备 `BAAI/bge-small-zh-v1.5` 的完整本地快照。将 Hugging Face 缓存根目录填入 `MIRROW_MEMORY_V2_MODEL_CACHE`，根目录下应有 `models--BAAI--bge-small-zh-v1.5/snapshots/<revision>`。设置 `MIRROW_MEMORY_V2_SEMANTIC_ENABLED=1` 和 `MIRROW_MEMORY_V2_SEMANTIC_BACKGROUND_REBUILD=1`，让后台在本机建立索引。词面检索可独立使用。授权数据、密钥、模型权重和聊天附件均由部署者自行准备。

仅当另行为习惯复核设置人民币预算时，按自己模型的价格填写环境变量 `MIRROW_HABIT_MODEL_RATES_CNY`。它是以模型配置 ID 为键的 JSON；每个模型包含 `input`、`cached_input`、`output` 三个每百万 token 的人民币单价。未设置预算的正常日结不需要这些价格。

## 入口与离线复验

| 入口 | 用途 |
| --- | --- |
| `/api/memory-v2/library/`、`/api/memory-v2/scenes/` 下的路由 | 记忆库、事件盒、日期和来源视图，具体子路由见本机 FastAPI 文档 |
| `GET /api/habit-radar/frequency?source_scope=formal_boxes` | 已发布事件盒的行为频次 |
| `GET /api/memory-v2/traces/by-assistant/{assistant_message_id}` | 查看某次回复的召回记录 |
| `GET /api/memory-v2/traces/{trace_id}/candidates/{rank}` | 查看当次候选的依据 |
| `GET /api/cognition/books/{domain}`、`GET /api/cognition/brief` | 读取本机对应认知书或简版 |
| `behavior_scheduler/deep_recall_tool.py` | 主模型可主动调用的深查工具，参数合同随源码发布 |

以上检视接口沿用本机访问限制。在后端虚拟环境安装 `pytest` 后，从 `ai-chat-backend` 运行 `python -m pytest -q tests`。新回归在临时目录使用合成对话与模型替身，验证日结、来源、重复计数、日记按时点读取和认知材料交接。托管模型最终写出的内容仍取决于部署者的配置与输入。

部分日期解析、检索排序和证据展开思路借鉴 AionsHome。本次发布只附实现及合成测试，不附生产存储或请求记录。

本地语义模型冒烟使用虚构问题和空白索引重新预热。日记与原句两种问法分别选到了对应材料；一个口语化的月度计数问题因歧义回退到事件检索。需要精确核对次数时，可直接使用正式盒频次入口。此次验收使用合成输入，未测量自然聊天的长期命中率。

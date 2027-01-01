"""当前可验证能力目录。

这个目录给自省和大脑架构生成器提供事实，不承担决策、语气或执行合同。
字段只描述能力的来源、状态、时效和边界；事件的可执行语义继续以
``event_catalog.EVENT_CATALOG`` 为唯一来源，聊天工具清单继续以
``behavior_scheduler.tools`` 的注册表为唯一来源。
"""
from __future__ import annotations
import copy
import json
from typing import Any
_BASE_CATALOG: tuple[dict[str, Any], ...] = ({'domain': '小机工作坊',
  'capability': '小作品工单、合作制作与主动分享',
  'state': 'available_when_workshop_enabled',
  'details': "工作坊支持两条公开制作路径：1) AI 可直接编写单文件轻程序或静态贺卡（action='craft'，仅支持 html/htm/svg/txt/md "
             '且有体积上限），不占用外部编程代理额度也不触发自动质检，通过基础检查即可预览或分享；2) '
             "交互应用、互动礼物与身体组件仍可按工单合作制作，自动独立质检默认关闭，仅在需要复核时显式调用（action='review'）。从主聊天打开分享的工作坊作品时会联动计入作品查看与打开次数，并把近期打开记录带回主聊天上下文。",
  'source': 'workshop.service + workshop.crafting + workshop.sharing + workshop.cabinet + workshop.chat_delivery',
  'freshness': 'persisted work order and delivery receipts',
  'limit': '后台自动交付只处理公开单。保密作品公开与分享同事务保存，文件或版本校验失败时仍保密；分享入出箱和实际消息投递分别记录，公开后已披露内容不可撤回。'},
 {'domain': '漫想运行态',
  'capability': '生产漫想区间自主规划',
  'state': 'available',
  'details': '默认运行时按 run→activity→node→decision/delivery '
             '组织计划、节点执行、复核、结算与分享；正常结束的内在记录与最后一次复核同时形成，已有自述可沿用，保存与分享仍分别执行；转活动保留复核选择的绝对等待时间，段内想法保存在经历，段末未尽想法与终态一起交给下一轮，留给书柜的阅读想法在下次挑材料时出现。规划可选择暂不开始新活动，等待时间持久保存而不创建活动卡；已有想法带有真实后继或规划已考虑的记录。用户回复会形成中断结算。活动目的、真实节点结果与停下原因随运行记录保存。查找记忆可排除本次已经读过的来源，无新结果时由复核决定是否继续。',
  'source': 'wander_manager/runtime_runner.py + runtime_store.py',
  'freshness': 'runtime state',
  'limit': '实际节点能力和对外分享取决于对应适配器、模型和客户端状态。'},
 {'domain': '漫想事件',
  'capability': '当前生产事件目录与目标语义',
  'state': 'available',
  'details': '事件名称、真实体验能力、目标模式和节点单位来自统一事件目录，初始规划与转活动使用同一份实时准入后的目录。',
  'source': 'wander_manager/event_catalog.py',
  'freshness': 'source-defined',
  'limit': '不在目录中的事件不会进入生产运行时计划白名单。'},
 {'domain': '漫想感知',
  'capability': '按目的选择现有感官取得实时证据；重复请求合并，手环多项即时指标可一次汇总读取',
  'state': 'available_when_sensory_tools_ready',
  'details': '自主追踪结合完整人格、兴趣、经历和当前问题，按设置名称选择已开启的摄像头，并自由组合手机屏幕、电脑屏幕、手机状态与健康数据；重复的感官请求在当轮自动合并，手环多项即时指标支持汇总读取（连续心率与每日趋势保持独立查询）。选择前复用主聊天同源的统一活动摘要，并读取本地物理／远程键鼠空闲与手机亮屏／熄屏采样，保留采样时间和新鲜、陈旧或未知状态；各来源保留完整文字回执及采集／分析状态，原图不进入持久经历。工具来源是否取得与本次问题是否已得到回答分别记录。',
  'source': 'wander_manager/checkup_execution.py + behavior_scheduler/sensory_execution.py + checkup_orchestrator.py',
  'freshness': 'per observation',
  'limit': '电脑摄像头需本地 CAMERA_DEVICE_INDEX '
           '或调用时明确索引；工具注册不代表设备可达；取得与分析分别记录，失败或未分析的来源保持未知，未取得可确认事实按自然停下收束。收到回复后不启动剩余采集、视觉调用或通知，重启不重放未知采集，最终分享不额外拍照。'},
 {'domain': '自省',
  'capability': '基于真实证据自查能力、核对历史并整理存量自我书',
  'state': 'available',
  'details': '自省可通过只读目录按需阅读自我书原文，并用只读书柜检索旧日记、对话、随笔或收藏核对历史；随后可自主对存量自我书执行至多 8 '
             '项限量、可逆的修订、合并、拆分或归档（当日新事仍由晚间日结消化），不动他者书与世界书，并在与日结互斥时安全顺延，同时在自省事件卡留下简短整理回执。',
  'source': 'wander_manager/self_reflection_adapter.py + cognition/self_reflection_cognition.py + self_book',
  'freshness': 'per reflection',
  'limit': '查阅至多 5 轮（每轮最多 6 条自我书与 3 条书柜查询）；单次自省最多执行 8 项存量自我书整理，单次合并最多合入 4 条旧页，单次拆分最多拆出 3 条新页；修订、合并、拆分与归档必须先读过 12000 '
           '字以内的完整原文且校验版本锁，核心条目不可归档。'},
 {'domain': '自省',
  'capability': '许愿板结构化生命周期',
  'state': 'available',
  'details': '自省可以提交单一结构化 wish_action 或 no-op，并可附带评论回复；愿望状态和评论线程由独立服务保存。',
  'source': 'wander_manager/wish_board_service.py',
  'freshness': 'persisted state',
  'limit': '愿望动作需要已有稳定身份和可核验的当前状态。'},
 {'domain': '小红书',
  'capability': 'AI 的专用 Android 真机只读浏览与可选双通道视频阅读',
  'state': 'available_when_dedicated_device_ready',
  'details': '专用手机上的官方 App 可取得推荐或搜索结果、进入帖子并用即时视觉理解整理内容；主聊天 xiaohongshu 行动包与漫想共用执行链路。'
             '支持首页推荐、公开主题搜索、指定账号与人类伙伴公开主页；顺序读取主页正文与图集，每批1–5篇，以task_id和成功节点游标续读，未见明确末尾时保持未完成。'
             '开启视频阅读总开关后（默认关闭），可启用本地抽帧与可选音轨分析（优先 scrcpy 同步内录画面与设备音频，受限时回退 adb screenrecord 或定时截屏，结合 FFmpeg 抽帧、可选 Whisper 语音转写与配乐分析）或小红书内置助手「点点」半屏摘要，按开启通道标明来源、音轨状态并持久化首读缓存，读后同样取得作者定位用于公开评论。',
  'source': 'wander_manager/xiaohongshu_adb.py + xhs_video + node_execution_adapter.py + xhs_browse_config.json',
  'freshness': 'per node',
  'limit': '登录、权限、设备连接、电量、风控提示、弹窗或证据不足会使节点跳过或失败。浏览本身只读；未开启视频阅读时跳过全屏视频换一篇，开启时限于已采关键帧、实测音轨与第三方摘要；不执行点赞、收藏、关注，读后评论或发布交由共用服务。'},
 {'domain': '小红书',
  'capability': '读取评论与艾特并自主回复',
  'state': 'available_when_interaction_adapter_and_device_ready',
  'details': '主聊天 xiaohongshu_interactions 和漫想查看评论与艾特共用原帖读取、AI 决策、回复认领与平台回执。独立手机通知组件仅发刷新信号，空闲时检查真实收件箱；AI '
             '可通过书柜查资料，再选择回复或读后离开。常驻事件只呈现处理进度、原述心绪和日期引用；书柜可按日期查本地互动索引，再展开领域库中的原帖、评论、回复及当时/当前回执，手机离线也能读取已存来源。',
  'source': 'xhs_interactions + wander_manager/xhs_interaction_runtime.py',
  'freshness': 'per native inbox read and reply receipt',
  'limit': '需要绑定账号、可达设备及通过真机验证的互动适配器。通知和列表发现不代表 AI 已读；原帖原生文字与可见评论之外，逐张采集已定位图集并由官方 Flash '
           '读取可见画面，保留图片序号、覆盖范围与局限；视频只读静帧，图片小字或裁切部分可能不可辨。视觉未知派发不自动重付，重复读取复用带时间的首次观察。来源重名、截断或定位不明确时阻断；回复最多500 '
           'UTF16单位，未知提交仅核验原任务。空闲提醒检查独立于普通漫想开关，短活动期间新聊天需等待它结束。'},
 {'domain': '小红书',
  'capability': '评论人工交接',
  'state': 'available_when_verified_post_link_ready',
  'details': 'xhs_posts 或漫想结算可寄实际读帖卡片和AI的草稿，由人类伙伴手动决定是否评论；共用本地帖子卡片边界。',
  'source': 'xhs_posts/cards.py + chat attachment boundary',
  'freshness': 'per requested handoff',
  'limit': '该交接不执行评论；独立图文发布能力使用已绑定AI账号。'},
 {'domain': '记忆理解',
  'capability': '当前对话、长期记忆、书柜、世界书与自我书检索',
  'state': 'available',
  'details': '上下文层按当前场景组织真实对话、Memory '
             'V2（带可配置召回超时保护）、场景锚点和结构化档案；同盒多件事在召回时按直接命中的事项各自展开已核验线性进展并去重旧盒记录；日结支持整天视角节点提炼与深度回忆按说话人／多关键词及原消息附图检索；Memory '
             'V2 另按周/月/季/年组织双主体时期状态，并在上下文前缀与认知画像时期视图中展示；他者书支持依据真实经历为值得长期记住的新人物建档、登记人类伙伴常用称呼与别名，并在同名时附带消歧提示；跨日习惯观察于第 '
             '7、28 天及之后每 30 天与常规日结解耦并按日期容量分批推进，回执支持多年度安全压缩。',
  'source': 'context_builder + Memory V2 + event_chronicle + cognition.habit_book_materials + '
            'cognition.receipt_compaction',
  'freshness': 'per request or persisted snapshot',
  'limit': '检索结果受索引、锚点和原始数据时效影响。'},
 {'domain': '开放线索',
  'capability': '保留、修改、暂放或结束未闭合关注',
  'state': 'available',
  'details': '开放线索独立于待办、提醒和长期记忆分类。每条挂念带固定记录／更新时间锚点，除主聊天工具与自然日结回顾外，主动表达与漫想结算也可通过副信道提交新增、改写、延续、暂放或放下（含审计缘由）；日记正文和这些新选择分开保存，已有挂念可用完整原句或稳定ID修改，书柜提供结束线索的只读查看。',
  'source': 'behavior_scheduler/open_loop_tool.py + open_loops + daily_close',
  'freshness': 'persisted state',
  'limit': '线索状态以本地权威存储为准；关注与事情的最近进展分别保留，进展原话变更后暂不可作为当前事实。'},
 {'domain': '具身感知',
  'capability': '用户状态、屏幕/输入活动、位置和设备健康数据',
  'state': 'available_when_source_fresh',
  'details': '感知事实带有观测时间、来源和可用性，含手机 6 档双光感与遮挡判定；健康心率与每日趋势改用轻量的手环同步通道（移除持续蓝牙 GATT 心率扫描）；家庭 WiFi 是主家在家/外出的自动位置依据，外出时 GPS '
             '可补充登记地点。位于室内落脚处范围且连接任意 WiFi 时，可推测在该处室内，无需逐处绑定网络；外出表示当前不在主家。',
  'source': 'silicon_perception + mobile relay',
  'freshness': 'latest source report',
  'limit': '手机权限、后台连接、传感器和网络状态会影响可用性；过期数据不会被当作当前事实。'},
 {'domain': '天气感知',
  'capability': '天气作为感知上下文注入',
  'state': 'available_when_weather_source_fresh',
  'details': '天气由感知源进入对话、哨兵和漫想上下文。',
  'source': 'silicon_perception weather source + context builder',
  'freshness': 'source-defined snapshot',
  'limit': '当前没有可供 AI 直接调用的独立天气工具。'},
 {'domain': '行动',
  'capability': '已注册的聊天工具、日程任务和本地设备行动',
  'state': 'available_for_registered_tools',
  'details': '实际聊天工具目录由行为调度器注册表产生；工具结果区分模型可消费结果和只供界面记录的结果。',
  'source': 'behavior_scheduler/tools.py + task_scheduler',
  'freshness': 'per invocation',
  'limit': '每项能力仍受自身设备、权限、服务和真实执行结果约束。'},
 {'domain': '行动',
  'capability': 'schedule_self_task',
  'scope': 'tool',
  'state': 'available',
  'details': '可以登记未来时间的自我任务，由任务调度器在到期时处理。',
  'source': 'behavior_scheduler/tools.py + task_scheduler',
  'freshness': 'per invocation',
  'limit': '任务时间和执行方式必须落在调度器接受的范围内。'},
 {'domain': '表达与档案',
  'capability': 'keep_in_mind',
  'scope': 'tool',
  'state': 'available',
  'details': '可以把主动选择保留的短句作为开放线索保存、暂放或结束。',
  'source': 'behavior_scheduler/open_loop_tool.py',
  'freshness': 'per invocation',
  'limit': '它不替代待办、提醒或长期记忆。'},
 {'domain': '后台连续性',
  'capability': '本地服务、WebSocket、手机中继和恢复运行态',
  'state': 'available_when_services_running',
  'details': '消息、主动运行态和设备请求由本地服务持久化并可在受支持的重启路径恢复。',
  'source': 'FastAPI + mobile_relay + wander runtime store',
  'freshness': 'latest health/runtime state',
  'limit': '系统省电、权限、网络或进程状态可能造成暂时不可用。'},
 {'domain': '电脑电源托管',
  'capability': '托管时段内自主安排 Windows 睡眠/休眠与唤醒',
  'state': 'available_when_power_policy_enabled',
  'details': '人类伙伴在设置页开启并指定托管时间段后，进入托管时间或处于漫想间隔时激活电源托管计划，正在执行的漫想活动结算后再激活；托管时段内 AI '
             '可决定睡眠时间与可选自动起床时间（允许不设起床时间），并结合未来闹钟排期自动提前唤醒。若同时开启夜间自动入睡日结，系统在识别窗内尚未完成闭日前会自动暂缓休眠等待闭日完成。系统按点醒、闹钟提前醒、人类伙伴提前开机或手动开机触发哨兵评估，可自主决定是否发消息，仍在托管时段内时也可顺带重设睡眠计划。',
  'source': 'windows_power_mcp + power_manager',
  'freshness': 'current policy, schedule and sleep/wake records',
  'limit': '默认关闭；未开启或不在托管时间段内不可规划睡眠；键鼠活动、实时聊天与后台任务运行期间自动顺延不强行休眠；早于未触发闹钟的回笼睡眠会被拒绝。'},
 {'domain': '经期与日历',
  'capability': '私聊按需简报、纪念日总览与事件纪同步、双轨节气节日及状态感知提醒',
  'state': 'available_in_main_chat',
  'details': '人类伙伴可在日历按日期维护经期与纪念日（可在日程管理面板的纪念日总览集中查看、定位或删除）；系统按公历与农历双轨离线同步中国重要节气（立春/惊蛰/春分/立夏/夏至/立秋/秋分/立冬/大雪/冬至）、传统节日、公历节日与法定休息日。通过 '
             'manage_calendar '
             '创建的纪念日直接生效并可删除非系统纪念日，新建或激活纪念日时会把建立年份同步写入事件纪重要事件。主聊天提及纪念日、生日、节日或节气时，按需注入当前生效纪念日、倒计时及近期/提及节日事实，时间上下文同步展示今日与未来 '
             '3 天内日程。默认 00:00 合并提醒当日特殊日期并在睡眠、勿扰、日结或离线时顺延。',
  'source': 'calendar_manager + calendar_manager.festivals + calendar_manager.chronicle_sync + '
            'calendar_manager.reminder_scheduler + context_builder.calendar_brief',
  'freshness': 'current calendar markings and dual-track synced calendar',
  'limit': '系统节日、节气与休息日不可删除；经期统计只反映日历标记，不自动创建经期提醒。'},
 {'domain': '自动入睡日结',
  'capability': '夜间自动入睡识别与闭日缓冲',
  'state': 'available_when_auto_sleep_enabled',
  'details': '人类伙伴开启夜间自动入睡日结后，夜间识别窗内若通过手环连续睡眠或室内长静默与手机灭屏识别到入睡，会先进入可撤销缓冲期并向手机推送提醒，发消息或亮屏使用手机均会自动撤销，到期后自动触发完整自然闭日。',
  'source': 'auto_sleep_day_end + miband.store + power_manager + mobile_relay',
  'freshness': 'current sleep/sensor observations and buffer timer',
  'limit': '需手动开启且至少确认手机灭屏，不会在手机离线时把断联误判为入睡。'},
 {'domain': '私聊语音',
  'capability': '支持音频直听与后台转写保留',
  'state': 'available_on_audio_routes',
  'details': '已开启音频传输的主聊天线路可以直接接收人类伙伴当前录音，自动转写在后台补齐；实际输入由语音来源说明标明，原录音作为本地附件保存，文字供后续普通历史与日结使用。',
  'source': 'voice_manager/native_input.py + behavior_scheduler',
  'freshness': 'per invocation',
  'limit': '同次工具续轮保留声音依据，下一条新消息不自动重传旧录音；未开启或拒收音频的线路沿用转写。'})


def _event_records() -> list[dict[str, Any]]:
    """从当前事件目录生成自省事实；导入失败时不伪造事件列表。"""
    try:
        from .event_catalog import EVENT_CATALOG
    except Exception:
        return []
    events: list[dict[str, Any]] = []
    for event_type, strategy in EVENT_CATALOG.items():
        events.append({'event_type': event_type.value, 'display_name': strategy.display_name, 'allowed_goal_modes': [mode.value for mode in strategy.allowed_goal_modes], 'default_goal_mode': strategy.default_goal_mode.value, 'default_goal_value': strategy.default_goal_value, 'min_goal_value': strategy.min_goal_value, 'max_goal_value': strategy.max_goal_value, 'node_unit': strategy.node_unit, 'external_signal': strategy.external_signal, 'experience': strategy.experience})
    return events

def get_capability_records() -> tuple[dict[str, Any], ...]:
    """Return a fresh factual snapshot for self-reflection and documentation."""
    records = [copy.deepcopy(record) for record in _BASE_CATALOG]
    records.append({
        'domain': '漫想书册',
        'capability': '随笔创作、重读与插画分享',
        'state': 'available_with_optional_illustrator',
        'details': '写成的随笔保存在本地漫想记录里，可按题目、关键词或正文查找。重读随笔时，读后插画可关联到实际读到的一句原文。',
        'source': 'wander_manager.essays + wander_manager.reading_illustrations',
        'freshness': 'persisted work and illustration receipts',
        'limit': '成图取决于本机配置的插画服务。书册保存与聊天分享分别记录。',
    })
    records.append({
        'domain': '小红书',
        'capability': '自主查看个人私信',
        'state': 'available_when_direct_message_adapter_and_device_ready',
        'details': '漫想可查看已配置账号收到、且已获本机准入的个人私信，并在读后选择回复或离开；同一批处理的消息与平台回执保存为节点事实。',
        'source': 'xhs_actions.dm_tool + xhs_actions.direct_messages + wander_manager',
        'freshness': 'per native inbox read and reply receipt',
        'limit': '需完成本机账号配置、设备连接和身份/授权核验。陌生来源、未获授权、无新来信或平台未核验的发送不会伪造为已处理。',
    })
    events = _event_records()
    if events:
        for record in records:
            if record.get('capability') == '当前生产事件目录与目标语义':
                record['events'] = events
                record['event_count'] = len(events)
                break
    return tuple(records)

def get_capability_catalog() -> str:
    """Serialize the current factual snapshot without instructions or secrets."""
    return json.dumps(list(get_capability_records()), ensure_ascii=False, separators=(',', ':'))
__all__ = ['get_capability_catalog', 'get_capability_records']

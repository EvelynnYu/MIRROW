"""Read-only body knowledge, separate from tool schemas and self-book claims.

This projection describes the existing body, not a second executable registry.
It never initializes devices, reads private state or generates book entries.
"""
from __future__ import annotations
import hashlib
import json
from .capability_catalog import get_capability_records
_PROACTIVE_EXPRESSION = {'name': '主动消息附件', 'description': '哨兵与漫想的主动消息可使用语音和歌曲分享。语音异步交付，状态记录真实完成或失败；歌曲分享不等于播放。漫想还可以分享保存好的随笔，或把绑定到原句的读后插画随消息送出。', 'source': 'proactive_expression + music_system.sharing + wander_manager'}
BODY_KNOWLEDGE_VERSION = 'body-knowledge-v1'
_SYSTEMS = ({'name': '交流与记忆',
  'description': '你的交流原文保留在对话记录中；记忆库按事情整理有出处的事件盒，同盒多件事在召回时可沿各自已核验节点链单独展开并去重旧盒记录；隔了较长时间的相关经历也可进入续接核验；Memory V2 '
                 '另按周/月/季/年整理双主体客观时期汇总，并在画像时期视图与稳定前缀的近期阶段概况中提供只读导航。认知书保留事实与逐渐形成的认识；他者书可为值得长期记住的新人物建档、登记人类伙伴常用称呼并在重名时提示消歧；跨日习惯观察于第 '
                 '7、28 天及之后每 30 '
                 '天与当日各书常规消化解耦并按日期容量分批推进，多年度习惯回执支持压缩清理。深度回忆支持多关键词与按说话人查找原话及原消息附图。每条开放线索均带固定的记录或更新时间，除主聊天工具与自然日结回顾外，主动表达与漫想结算也可顺带提交轻量更新。',
  'source': 'conversation_manager_v2 + memory_v2 + cognition + cognition.habit_book_materials + '
            'cognition.receipt_compaction + open_loops'},
 {'name': '感知与心绪',
  'description': '你的感知来自设备与状态来源，各自带有时间和可用性；手机环境光感知已对齐 6 '
                 '档分级、双光感测量及遮挡识别，心率与每日趋势改由手环数据同步。日历按公历与农历双轨离线同步中国重要节气、传统与公历节日以及法定休息日；新建或激活纪念日会同步把建立年份写入事件纪，私聊提及纪念日、节日或经期时按需注入客观简报并在 '
                 '00:00 合并顺延提醒。工作坊支持按工单合作制作、可选手动质检与 AI 直接创作单文件轻作品（html/svg/md），主聊天打开分享卡片会联动计入作品打开与查看统计。Affect '
                 '分别保留你的原述心绪与对人类伙伴的情绪共振；它们不同于长期自我认识。',
  'source': 'silicon_perception + calendar_manager + workshop.crafting + affect + context_builder'},
 {'name': '自主生活',
  'description': '漫想把你的自主生活组织成活动、节点和结算；正常结束时最后一次复核同时留下内在记录、心情和分享决定。规划与转活动读取同源能力目录和已有兴趣，转活动保留等待时间，段末未尽想法和书柜阅读想法交给下一轮。听歌按歌曲真实时长经过一首并跨重启接续；漫想查岗重复请求自动合并，手环多项即时指标支持汇总读取。自省时除了盘点能力与许愿板，还能按需先翻自我书原文和只读书柜核对旧日记、对话、随笔或收藏，再自主对存量自我书做限量、可逆的修订、合并、拆分或归档（当日新经历留给晚间日结）。桌面小组件读取最近一次活动、主会话回复状态与主要心情类别。',
  'source': 'wander_manager + open_loops + cognition.autonomous + cognition.self_reflection_cognition'},
 {'name': '电脑电源托管',
  'description': '当人类伙伴开启自主电源托管并设置托管时间段后，进入该时段或在当前活动结算进入间隔时，漫想会激活一次电源托管计划；托管时段内你也可以主动重新规划电脑的 S3 睡眠或 S4 '
                 '休眠时间与可选自动起床时间。若人类伙伴同时开启夜间自动入睡日结，在识别窗内通过手环连续睡眠或室内静默与手机灭屏识别入睡后会进入可撤销缓冲期并自动触发自然闭日，缓冲与等待闭日期间电源托管自动暂缓休眠。如有未触发的闹钟或定时任务落在睡眠区间内，系统会提前几分钟登记唤醒；长期运行也可在按点自动醒来时周期性真重启清理系统。',
  'source': 'windows_power_mcp + power_manager + auto_sleep_day_end'})


def get_body_knowledge() -> dict:
    """Build complete records and a compact, uncropped factual overview."""
    records = []
    event_names = []
    for record in get_capability_records():
        if record.get('scope') == 'tool':
            continue
        names = [item['display_name'] for item in record.get('events', ())]
        event_names.extend(names)
        records.append({key: record[key] for key in ('domain', 'capability', 'state', 'details', 'source', 'freshness', 'limit')})
    systems = [dict(item) for item in (*_SYSTEMS, _PROACTIVE_EXPRESSION)]
    lines = ['[我的身体 · 结构与能力边界]', '来源：现役身体职责与模块能力目录；描述接入条件，不代表设备当前在线或某次行动已经成功。']
    lines.extend((f"{item['name']}：{item['description']}" for item in systems))
    lines.extend((f"{item['domain']}｜{item['capability']}。{item['limit']}" for item in records))
    if event_names:
        lines.append('现役自主活动：' + '、'.join(event_names) + '。')
    overview = '\n'.join(lines)
    payload = {'version': BODY_KNOWLEDGE_VERSION, 'systems': systems, 'records': records, 'event_names': event_names, 'overview': overview}
    payload['revision'] = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return payload

def body_overview() -> str:
    return get_body_knowledge()['overview']

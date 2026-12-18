"""Small deterministic text primitives for selected tool-result fields.

This is presentation, not a semantic summarizer. Callers select their own
domain fields; source prose is never shortened or regenerated.
"""
from datetime import datetime, timedelta, timezone

_TIME_FIELDS = {'created_at', 'updated_at', 'started_at', 'ended_at', 'completed_at',
                'retrieved_at', 'observed_at', 'captured_at', 'reading_submitted_at'}


def _time(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return value
    try:
        return datetime.fromtimestamp(value, timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S 北京时间')
    except (ValueError, OverflowError, OSError):
        return '时间无法解析'

LABELS = {
    'title': '标题', 'name': '名称', 'content': '正文', 'text': '原文', 'body': '正文',
    'status': '状态', 'state': '状态', 'source': '来源', 'scope': '范围',
    'total': '共计', 'offset': '本页起点', 'next_offset': '下一页起点',
    'items': '条目', 'created_at': '记录时间', 'date': '日期', 'revision': '版本',
    'id': '编号', 'work_id': '作品编号', 'chapter_id': '章节编号',
    'run_id': '阅读编号', 'event_id': '事件编号', 'topic_id': '主题编号',
    'entry_id': '书页编号', 'subject_id': '认识对象', 'knower_id': '认识主体',
    'domain': '类别', 'kind': '类型', 'basis': '依据', 'context': '适用情境',
    'section': '分区', 'types': '认识类型', 'areas': '领域',
    'role': '说话人', 'confirmation': '确认情况', 'summary': '摘要',
    'source_kind': '作品来源', 'author_origin': '创作归属', 'author_credit': '署名',
    'author_label': '作者', 'publication_status': '发表情况', 'phase': '创作阶段',
    'work': '作品', 'chapter': '章节', 'chapters': '章节目录', 'plan': '计划原文',
    'chapter_plan': '章节计划', 'creation': '当前创作', 'consensus': '共识原文',
    'outline': '大纲原文', 'outline_status': '大纲状态', 'draft': '草稿',
    'chapter_count': '章节数', 'reading_stats': '阅读统计', 'read_count': '阅读次数',
    'text_included': '本次包含正文', 'has_text': '已有正文', 'keyword': '主题',
    'details': '说明', 'description': '说明', 'freshness': '时效', 'limit': '能力边界',
    'capability': '能力', 'systems': '系统', 'records': '能力记录',
    'coverage': '覆盖范围', 'limitations': '读取局限', 'page': '页码',
    'observation': '画面观察', 'visible_text': '图中文字', 'omitted_chars': '未取得字数',
    'article_text': '原帖文字', 'image_observations': '图片观察',
    'retrieved_at': '读取时间', 'content_summary': '内容摘要',
    'scope_type': '阅读范围类型', 'scope_label': '阅读范围',
    'started_at': '开始时间', 'completed_at': '完成时间', 'ended_at': '结束时间',
    'start_chapter_id': '起始章节', 'end_chapter_id': '结束章节',
    'read_chapters': '已读章节', 'total_chapters': '总章节数',
    'acquired_count': '已取得篇数', 'goal_count': '目标篇数',
    'listing_coverage': '目录覆盖', 'query': '查找目标', 'task_id': '续读任务编号',
    'updated_at': '更新时间', 'chapter_title': '章节标题', 'chapter_kind': '章节类型',
    'k_note': 'K的原述感想', 'k_impression': 'K的原述感受', 'reading_note': '阅读笔记',
    'range_summary': '本次阅读概况', 'range_completed': '所选范围已完成', 'range_kind': '阅读范围',
    'selected_chapter_ids': '选读章节', 'actual_completed_chapter_ids': '实际读完章节',
    'completed_chapter_ids': '登记完成章节', 'current_chapter_id': '当前章节', 'pace': '阅读方式',
    'error': '执行阻碍', 'overall_error': '整体回顾阻碍', 'overall_state': '整体回顾状态',
    'current_covered_chapter_ids': '当前版本已读章节', 'current_version_covered': '当前版本已全读',
    'full_range_read_count': '全目录读完次数', 'finished_book_read_count': '完结全书读完次数',
    'current_full_range_read_count': '当前版本全读次数', 'partial_range_read_count': '部分范围读完次数',
    'unknown_range_read_count': '范围未记录次数', 'summary_state': '摘要有效性',
    'version_state': '阅读版本记录', 'reading_material_available': '已保存阅读材料',
    'overall_material_available': '已保存回顾材料', 'reading_submitted_at': '章节提交时间',
    'captured_at': '画面取得时间', 'capture_status': '画面采集状态',
}

# Only schema-enumerated fields are translated. User/AI/source prose stays exact.
_ENUM_FIELDS = {'state', 'status', 'summary_state', 'version_state', 'author_side',
                'actor_relationship', 'coverage', 'listing_coverage', 'scope',
                'overall_state', 'range_kind', 'publication_status'}
_ENUM_TEXT = {
    'open': '开放', 'closed': '已关闭', 'home': '本家', 'visitor': '来访方',
    'human_verified': '已核验为人类伙伴', 'unread_gap':'红点对应的条目还有未核对部分，下次继续', 'badge_clear':'评论和@没有未读标记',
    'badge_unavailable':'未能辨认分类红点', 'visible_notifications_only': '仅本次可见通知',
    'partial': '部分', 'explicit_end': '已观察到目录末尾', 'all': '全部', 'count': '指定数量',
    'unknown': '尚未确认', 'current': '与当前正文一致', 'stale': '与当前正文不一致',
    'missing': '缺失', 'version_unknown': '版本未确认', 'recorded': '已保存版本依据',
    'completed': '已完成', 'pending': '待处理', 'stopped': '已停止', 'queued': '排队中',
    'reading': '读取中', 'running': '进行中', 'failed': '未完成', 'full_directory': '全目录',
    'analyzed': '已分析', 'unparsed_return': '分析未解析', 'truncated_return': '分析被截断',
    'filtered_return': '分析被过滤', 'dispatch_result_unknown': '已发起分析，结果未知',
    'not_dispatched': '尚未分析', 'capture_unavailable': '未取得画面',
    'configuration_unavailable': '分析服务未就绪', 'available': '已接入',
    'available_when_workshop_enabled': '工作坊开启时可用',
    'available_when_sensory_tools_ready': '感官就绪时可用',
    'available_when_dedicated_device_ready': '专用手机就绪时可用',
    'available_when_account_and_device_ready': '账号与手机就绪时可用',
    'available_when_interaction_adapter_and_device_ready': '互动入口与手机就绪时可用',
    'available_when_verified_post_link_ready': '已核验帖子链接可用时可用',
    'available_when_sources_ready': '资料来源就绪时可用',
    'available_when_source_fresh': '观测来源新鲜时可用',
    'available_when_weather_source_fresh': '天气来源新鲜时可用',
    'available_for_registered_tools': '依当前已注册能力可用',
    'proposal_only_execution_disabled': '仅能形成提案，执行未开放',
    'available_when_services_running': '本地服务运行时可用',
}


def _value(key, value):
    if key in _TIME_FIELDS:
        return _time(value)
    if key in _ENUM_FIELDS and isinstance(value, str):
        return _ENUM_TEXT.get(value, value)
    return value


def notification_methods(methods):
    return '、'.join({'popup': '弹窗通知', 'message': '聊天消息'}.get(m, m) for m in methods) or '无'


def block(value, labels=None, *, omit=()):
    """Render already-selected material without JSON quoting or truncation."""
    labels = LABELS | (labels or {})
    if isinstance(value, dict):
        return '\n'.join(f'{labels.get(k, k)}：{block(_value(k, v), labels, omit=omit)}'
                         for k, v in value.items() if k not in omit and v not in (None, '', [], {}))
    if isinstance(value, list):
        return '\n'.join(f'{i}. {block(v, labels, omit=omit)}' for i, v in enumerate(value, 1))
    if isinstance(value, bool):
        return '是' if value else '否'
    return str(value)


def fields(value, names, *, labels=None):
    return block({k: value[k] for k in names if k in value}, labels)


STATES = {
    'ok': '已取得', 'success': '已完成', 'published': '已在平台核验发布',
    'previewed': '仅预览，尚未发布', 'observed': '已发现通知，原文尚未读取',
    'read': '已取得原文', 'partial_success': '部分完成',
    'submitting': '正在提交，结果尚未确认', 'submitted_unverified': '已尝试提交，平台结果尚未核验',
    'blocked': '执行受阻', 'failed': '未完成', 'draft': '草稿',
    'preparing': '准备尚未确认', 'not_found': '未找到匹配记录',
    'ambiguous': '存在多个匹配，请按编号选择', 'choose_chapter': '请选择要读取的章节',
    'scope_required': '缺少本轮章节读取范围，尚未返回正文',
    'already_returned': '本轮已返回该章正文，本次不重复返回',
    'chapter_limit': '本轮章节读取额度已用完，尚未返回此章正文',
    'source_unavailable': '所选来源当前不可用',
    'unsupported_event_section': '该历史事件不支持所选读取分区',
}


def state(value):
    code = str(value or '')
    return STATES.get(code, f'状态待确认（{code}）' if code else '状态尚未确认')

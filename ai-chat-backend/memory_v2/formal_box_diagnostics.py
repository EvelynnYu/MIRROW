"""Project formal-box failures for receipts and the existing issue panel."""
from collections import Counter

from .formal_box_policy import DRAFT_VERSION, FINAL_VERSION

_STAGES = {DRAFT_VERSION: 'draft', FINAL_VERSION + ':groups': 'groups',
           FINAL_VERSION + ':summaries': 'summaries', FINAL_VERSION + ':day_nodes': 'day_nodes'}
_STATUSES = {'contract_error', 'checkpoint_error', 'provider_error', 'source_changed'}
_RECOVERY = {'bounded_contract_repair', 'contract_repair_exhausted'}
_LABELS = {
    'correction_outside_box': '更正引用不属于本盒',
    'activity_phase_limit': '活动阶段数超过约定',
    'occasion_unreferenced': '同次编号没有挂到盒上',
    'occasion_reference': '盒的同次编号缺失或引用无效',
    'source_coverage': '来源分配不完整',
    'source_reference': '来源或片段引用无效',
    'box_membership': '摘要与分盒目录不一致',
    'fields': '输出字段不符合约定',
    'json_invalid': '返回不是完整有效JSON',
    'checkpoint_changed': '保存结果或请求身份不一致',
    'output_unknown': '已发出请求尚无可恢复返回',
    'provider_failed': '模型调用未取得有效返回',
    'output_truncated': '模型输出达到长度上限，结果被截断',
    'other_contract_check': '输出校验未通过',
}
_CODES = {
    'formal_groups_correction_ref': 'correction_outside_box',
    'formal_groups_activity_too_long': 'activity_phase_limit',
    'formal_groups_occasion_unreferenced': 'occasion_unreferenced',
    'formal_groups_occasion_missing': 'occasion_reference',
    'formal_groups_occasion_ref': 'occasion_reference',
    'formal_groups_coverage': 'source_coverage', 'formal_box_source_coverage': 'source_coverage',
    'formal_groups_sources': 'source_reference', 'formal_groups_part_refs': 'source_reference',
    'formal_groups_part_refs_unknown': 'source_reference', 'formal_box_source_refs': 'source_reference',
    'formal_box_evidence_ref': 'source_reference', 'formal_summary_batch_evidence_ref': 'source_reference',
    'formal_summary_box_id': 'box_membership', 'formal_summary_missing_box': 'box_membership',
    'formal_summary_group_changed': 'box_membership',
    'formal_day_nodes_box_id': 'box_membership',
    'formal_box_output_unknown': 'output_unknown', 'formal_box_provider_failed': 'provider_failed',
    'formal_box_output_truncated': 'output_truncated',
    'JSONDecodeError': 'json_invalid',
}
for _code in ('formal_groups_root', 'formal_groups_activity', 'formal_groups_box',
              'formal_groups_activity_ref', 'formal_groups_duplicate_affair_id',
              'formal_groups_corrections', 'formal_groups_assignment', 'formal_groups_part_assignments',
              'formal_groups_occasions', 'formal_groups_occasion',
              'formal_box_root', 'formal_box_fields', 'formal_box_text_required', 'formal_box_behavior',
              'formal_box_participants', 'formal_box_subject_missing', 'formal_box_receipt_subject',
              'formal_box_category', 'formal_box_keywords', 'formal_box_owned_parts_required',
              'formal_summary_root', 'formal_summary_fields', 'formal_summary_quotes',
              'formal_day_nodes_root', 'formal_day_nodes_fields'):
    _CODES[_code] = 'fields'
for _code in ('formal_box_checkpoint_identity', 'formal_box_output_changed', 'formal_box_source_manifest',
              'formal_summary_batch_plan_invalid', 'formal_summary_batch_plan_identity',
              'formal_summary_batch_plan_changed', 'formal_summary_batch_plan_boxes',
              'formal_summary_batch_plan_request_changed'):
    _CODES[_code] = 'checkpoint_changed'


def project_formal_failure(report):
    """Keep fixed categories and counts; model-chosen activity IDs stay private."""
    if not isinstance(report, dict):
        return {}
    stage = report.get('stage')
    if not isinstance(stage, str):
        return {}
    forwarded = report.get('kind') == 'formal_box' and stage in _STAGES.values()
    stage = stage if forwarded else _STAGES.get(stage.removesuffix(':repair'))
    status = report.get('status')
    if not stage or not isinstance(status, str) or status not in _STATUSES:
        return {}
    checks = Counter()
    if forwarded:
        for check in report.get('checks', []):
            if (isinstance(check, dict) and isinstance(check.get('code'), str)
                    and check['code'] in _LABELS and type(check.get('count')) is int
                    and check['count'] > 0):
                checks[check['code']] += check['count']
    else:
        error = report.get('error_code')
        for part in error.split(';') if isinstance(error, str) else []:
            code, _, detail = part.partition(':')
            category = _CODES.get(code, 'other_contract_check')
            checks[category] += len(detail.split(',')) if code == 'formal_groups_activity_too_long' and detail else 1
    if not checks and status != 'source_changed':
        checks['provider_failed' if status == 'provider_error' else 'other_contract_check'] = 1
    result = {'kind': 'formal_box', 'stage': stage, 'status': status,
              'checks': [{'code': code, 'count': count} for code, count in checks.items()]}
    for key in ('request_count', 'summary_batch_index', 'summary_batch_count'):
        value = report.get(key)
        if type(value) is int and value >= (0 if key == 'request_count' else 1):
            result[key] = value
    recovery = report.get('recovery')
    if isinstance(recovery, str) and recovery in _RECOVERY:
        result['recovery'] = recovery
    if report.get('retry_requires_operator') is True:
        result['retry_requires_operator'] = True
    return result


def failure_description(diagnostic):
    item = project_formal_failure(diagnostic)
    if not item:
        return ''
    stage = {'draft': '关闭盒摘要', 'groups': '日末分盒', 'summaries': '正式盒摘要',
             'day_nodes': '整日事件节点'}[item['stage']]
    batch = item.get('summary_batch_index')
    if batch:
        stage += f'第{batch}批'
    if item['status'] == 'source_changed':
        return stage + '：来源已变化，本次结果未提交。'
    reason = stage + '：' + '；'.join(
        _LABELS[c['code']] + (f"（{c['count']}处）" if c['count'] > 1 else '')
        for c in item['checks']) + '。'
    if item.get('recovery') == 'contract_repair_exhausted':
        reason += ' 一次纠错已用完，结果仍未通过。'
    elif item.get('recovery') == 'bounded_contract_repair':
        reason += ' 原返回已保存，需定向纠错。'
    if item.get('retry_requires_operator'):
        reason += ' 已保存失败结果，等待显式恢复；重读不会重新调用模型。'
    return reason

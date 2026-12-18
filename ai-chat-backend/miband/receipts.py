"""Readable health receipts; native samples and their timestamps stay unchanged."""
from datetime import datetime

from .store import TZ


def recorded_time(value):
    if value is None or value == '':
        return '时间未知'
    try:
        if isinstance(value, (int, float)):
            at = datetime.fromtimestamp(value, TZ)
        else:
            at = datetime.fromisoformat(str(value))
            at = at.replace(tzinfo=TZ) if at.tzinfo is None else at.astimezone(TZ)
    except (ValueError, OverflowError, OSError):
        return '时间无法解析'
    return at.strftime('%Y-%m-%d %H:%M:%S')


def duration_text(seconds):
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return ' '.join(f'{n} {unit}' for n, unit in
                    ((hours, '小时'), (minutes, '分钟'), (seconds, '秒')) if n) or '0 秒'


def observation_receipt(data, key=None):
    lines = ['小米手环7（手机蓝牙同步；时间为北京时间）']
    hr = data.get('heart_rate') if key in (None, 'heart_rate') else None
    if hr:
        lines.append(f"心率：{hr['value']} 次/分钟；测于 {recorded_time(hr['measured_at'])}"
                     + ('；已过期' if hr['stale'] else ''))
    steps = data.get('steps') if key in (None, 'steps') else None
    if steps:
        lines.append(f"{steps['date']} 已同步分钟步数合计：{steps['value']} 步；可能未覆盖全天")
        lines.append(f"记录范围：{recorded_time(steps.get('coverage_start'))} 至 "
                     f"{recorded_time(steps['measured_at'])}"
                     + ('；已过期' if steps['stale'] else ''))
    sleep = data.get('sleep') if key in (None, 'sleep') else None
    if sleep:
        lines.append(f"结束日期归属 {sleep['date']} 的睡眠分钟累计："
                     f"{duration_text(sleep['total_sleep_min'] * 60)}")
        for i, session in enumerate(sleep.get('sessions', []), 1):
            lines.append(f"时段 {i}：{recorded_time(session['start_at'])} 至 "
                         f"{recorded_time(session['end_at'])}；已记录 "
                         f"{duration_text(session['total_sleep_min'] * 60)}"
                         + ('；时段已结束' if session['complete'] else '；尚未确认结束'))
        lines.append('设备历史记录，不代表当前正在睡觉；睡眠分期尚未经校准。')
    return '\n'.join(lines)


def heart_stats_receipt(stats, seconds, source):
    lines = [f"{source}最近 {duration_text(seconds)}的心率（{stats['count']} 次采样）："
             f"最低 {stats['min']}、最高 {stats['max']}、平均 {stats['avg']:g} 次/分钟"]
    if stats.get('latest') is not None:
        lines.append(f"最近一次 {stats['latest']} 次/分钟")
    return '\n'.join(lines)

"""Objective device facts; no wake-up or behavior decisions."""
from datetime import datetime
from .store import overview, TZ


def facts():
    data = overview()
    if not data['available']:
        return ''
    parts = ['小米手环7（手机蓝牙同步）']
    hr = data.get('heart_rate')
    if hr:
        ts = datetime.fromtimestamp(hr['measured_at'], TZ).strftime('%m-%d %H:%M')
        parts.append(f"心率{hr['value']}bpm，测于{ts}" + ('，已过期' if hr['stale'] else ''))
    steps = data.get('steps')
    if steps:
        parts.append(f"{steps['date']} 手环记录 {steps['value']} 步（仅手环同步，非手机总步数）")
    sleep = data.get('sleep')
    if sleep:
        hours, mins = divmod(max(0, int(sleep['total_sleep_min'])), 60)
        if hours > 0 and mins > 0:
            dur = f"{hours}小时{mins}分钟"
        elif hours > 0:
            dur = f"{hours}小时"
        else:
            dur = f"{mins}分钟"
        parts.append(f"设备睡眠记录（{sleep['date']}）：约{dur}（历史记录，不等于当前入睡状态）")
    return '；'.join(parts)


def query(action):
    data = overview()
    key = {'heart_rate_continuous': 'heart_rate', 'daily': None, 'all_health': None}.get(action, action)
    if key in ('spo2','stress','pai','respiratory_rate'):
        return None
    if not data.get('available') or (key and not data.get(key)):
        return None
    from .receipts import observation_receipt
    return observation_receipt(data, key)

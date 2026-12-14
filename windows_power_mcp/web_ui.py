"""Zero-dependency local web settings UI for standalone windows-power-mcp."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from .models import SafetyCheckResult, SleepMode
from .server import default_db_path
from .service import PowerManagementService
from .store import PowerStore
from .win_backend import windows_idle_seconds


def _default_ui_port() -> int:
    raw = str(os.getenv("WINDOWS_POWER_MCP_UI_PORT", "8765") or "8765").strip()
    try:
        port = int(raw)
        return port if 1 <= port <= 65535 else 8765
    except ValueError:
        return 8765


def _windows_idle_guard(policy) -> SafetyCheckResult:
    if not policy.safety_idle_seconds:
        return SafetyCheckResult(allowed=True)
    idle = windows_idle_seconds()
    if idle < policy.safety_idle_seconds:
        return SafetyCheckResult(allowed=False, reason="recent_input", retry_after_seconds=30)
    return SafetyCheckResult(allowed=True)


_HTML_PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Windows 电源托管设置 · windows-power-mcp</title>
<style>
  :root {
    --bg: #f6f7f9;
    --card: #ffffff;
    --border: #dfe4ea;
    --text: #1f2937;
    --muted: #5b6472;
    --accent: #2563eb;
    --ok: #15803d;
    --err: #b91c1c;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #11161d;
      --card: #19202a;
      --border: #2c3543;
      --text: #e5e7eb;
      --muted: #9aa4b2;
      --accent: #60a5fa;
      --ok: #4ade80;
      --err: #f87171;
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    padding: 24px 16px 48px;
    font-family: "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
  }
  .wrap { max-width: 820px; margin: 0 auto; display: grid; gap: 16px; }
  .head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
  h1 { margin: 0 0 4px; font-size: 1.35rem; }
  h2 { margin: 0 0 10px; font-size: 1.02rem; }
  .muted { color: var(--muted); font-size: 0.88rem; margin: 0; }
  .card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px 18px;
  }
  .row-between { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
  .pill {
    font-size: 0.8rem;
    padding: 3px 10px;
    border-radius: 999px;
    border: 1px solid var(--border);
    color: var(--muted);
  }
  .pill.active { color: var(--ok); border-color: rgba(34, 197, 94, 0.45); }
  .banner {
    padding: 10px 12px;
    border-radius: 8px;
    font-size: 0.88rem;
    display: none;
  }
  .banner.show { display: block; }
  .banner.ok { border: 1px solid rgba(34, 197, 94, 0.45); color: var(--ok); }
  .banner.err { border: 1px solid rgba(239, 68, 68, 0.45); color: var(--err); }
  .meta-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 12px;
    margin: 10px 0 14px;
  }
  .meta-grid small { display: block; color: var(--muted); font-size: 0.78rem; }
  .meta-grid strong { display: block; font-size: 0.95rem; margin-top: 2px; }
  .form-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 12px;
    margin-top: 12px;
  }
  label.field { display: grid; gap: 5px; font-size: 0.84rem; color: var(--muted); }
  input, select {
    width: 100%;
    padding: 7px 10px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--text);
    font-size: 0.9rem;
  }
  .time-row { display: flex; gap: 6px; align-items: center; }
  .time-row input { flex: 1; min-width: 0; }
  .toggle-line { display: flex; align-items: center; gap: 8px; font-size: 0.92rem; cursor: pointer; margin: 8px 0; }
  .toggle-line input { width: auto; }
  .actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
  button {
    cursor: pointer;
    border-radius: 8px;
    padding: 7px 14px;
    font-size: 0.88rem;
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--text);
  }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  .plan-box {
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
    background: var(--bg);
    display: grid;
    gap: 6px;
    font-size: 0.88rem;
  }
  .hist-list { display: grid; gap: 8px; margin-top: 8px; }
  .hist-item {
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
    background: var(--bg);
    font-size: 0.86rem;
  }
  .readiness-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 8px 14px;
    font-size: 0.86rem;
    color: var(--muted);
  }
  ul.notes { margin: 8px 0 0; padding-left: 18px; color: var(--err); font-size: 0.85rem; }
</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <div>
      <h1>Windows 自主电源托管</h1>
      <p class="muted">配套 <code>windows-power-mcp</code> 本地设置面板，与 MCP 服务共用同一 SQLite 数据库。</p>
    </div>
    <button id="refreshBtn" type="button">刷新状态</button>
  </div>

  <div id="banner" class="banner" role="status"></div>

  <section class="card">
    <div class="row-between">
      <h2>当前托管与生效计划</h2>
      <span id="windowPill" class="pill">读取中</span>
    </div>
    <div class="meta-grid">
      <div><small>当前托管窗口</small><strong id="metaWindow">--</strong></div>
      <div><small>最近一次唤醒</small><strong id="metaLastWake">尚无记录</strong></div>
      <div><small>系统上次真启动</small><strong id="metaBoot">--</strong></div>
    </div>
    <div id="planBox" class="plan-box">正在读取当前计划…</div>
    <div class="actions">
      <button id="cancelPlanBtn" type="button">取消当前计划</button>
      <button id="declineBtn" type="button">跳过本时段睡眠</button>
    </div>
  </section>

  <section class="card">
    <h2>托管规则与每日默认作息</h2>
    <label class="toggle-line">
      <input id="fEnabled" type="checkbox">
      <span>开启自主电源托管（首次安装默认关闭）</span>
    </label>
    <div class="form-grid">
      <label class="field">
        <span>托管开始时间</span>
        <input id="fWinStart" type="time">
      </label>
      <label class="field">
        <span>托管结束时间（支持跨午夜）</span>
        <input id="fWinEnd" type="time">
      </label>
      <label class="field">
        <span>每日默认入睡时间（可选，留空由客户端自主安排）</span>
        <div class="time-row">
          <input id="fDefSleep" type="time">
          <button id="clrDefSleepBtn" type="button">清空</button>
        </div>
      </label>
      <label class="field">
        <span>每日默认起床时间（可选，留空代表手动唤醒）</span>
        <div class="time-row">
          <input id="fDefWake" type="time">
          <button id="clrDefWakeBtn" type="button">清空</button>
        </div>
      </label>
      <label class="field">
        <span>电脑休息方式</span>
        <select id="fMode">
          <option value="sleep">S3 睡眠（零写盘护 SSD）</option>
          <option value="hibernate">S4 休眠（完全断电）</option>
        </select>
      </label>
      <label class="field">
        <span>闹钟提前唤醒（分钟）</span>
        <input id="fAlarmLead" type="number" min="0" max="60">
      </label>
      <label class="field">
        <span>睡前键鼠空闲保护（秒）</span>
        <input id="fIdleSec" type="number" min="0" max="3600">
      </label>
      <label class="field">
        <span>定期真重启周期（天）</span>
        <input id="fRebootDays" type="number" min="1" max="90">
      </label>
    </div>
    <label class="toggle-line" style="margin-top:10px">
      <input id="fRebootEnabled" type="checkbox">
      <span>按计划醒来且达到周期天数时执行一次真重启清理系统</span>
    </label>
    <div class="actions">
      <button id="savePolicyBtn" class="primary" type="button">保存托管规则</button>
    </div>
  </section>

  <section class="card">
    <h2>手动设置单次睡眠计划</h2>
    <p class="muted">入睡时间需落在当前托管时段内；起床时间留空表示手动开机。</p>
    <div class="form-grid">
      <label class="field">
        <span>入睡时间（HH:MM 或 YYYY-MM-DDTHH:MM）</span>
        <input id="sSleepAt" type="text" placeholder="例如 02:00 或 now">
      </label>
      <label class="field">
        <span>起床时间（可选）</span>
        <input id="sWakeAt" type="text" placeholder="例如 08:00（留空为手动开机）">
      </label>
      <label class="field">
        <span>备注（可选）</span>
        <input id="sNote" type="text" placeholder="例如 今晚早些睡">
      </label>
    </div>
    <div class="actions">
      <button id="saveScheduleBtn" class="primary" type="button">登记睡眠计划</button>
    </div>
  </section>

  <section class="card">
    <h2>作息与醒来历史</h2>
    <div id="histList" class="hist-list">暂无记录</div>
  </section>

  <section class="card">
    <h2>本机 Windows 电源环境（只读体检）</h2>
    <div id="readinessGrid" class="readiness-grid">正在检测…</div>
    <ul id="readinessNotes" class="notes"></ul>
  </section>
</div>

<script>
const REASON_LABELS = {
  scheduled: '按点自动醒来',
  alarm_early_wake: '闹钟提前叫醒',
  manual_early_wake: '提前手动开机',
  manual_no_wake_time: '手动开机（未设起床）',
  unexpected_resume: '意外恢复',
};
const STATUS_LABELS = {
  scheduled: '已登记待执行',
  sleeping: '休眠中',
  completed: '已完成',
  cancelled: '已取消',
  interrupted: '已提前结束',
  declined: '本时段暂不睡',
};

function fmt(raw) {
  if (!raw) return '未设置';
  const s = String(raw).replace('T', ' ');
  return s.length >= 16 ? s.slice(0, 16) : s;
}

function showBanner(msg, isError = false) {
  const el = document.getElementById('banner');
  el.textContent = msg;
  el.className = 'banner show ' + (isError ? 'err' : 'ok');
}

function elText(tag, text) {
  const n = document.createElement(tag);
  n.textContent = text;
  return n;
}

async function api(path, opts) {
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    throw new Error((data && (data.detail || data.message || data.error)) || ('HTTP ' + res.status));
  }
  return data;
}

function renderStatus(st) {
  const p = st.policy || {};
  const pill = document.getElementById('windowPill');
  if (!p.enabled) {
    pill.textContent = '已关闭';
    pill.className = 'pill';
  } else if (st.in_managed_window) {
    pill.textContent = '托管时段进行中';
    pill.className = 'pill active';
  } else {
    pill.textContent = '当前在时段外';
    pill.className = 'pill';
  }
  document.getElementById('metaWindow').textContent = fmt(st.window_start) + ' ~ ' + fmt(st.window_end);
  const ls = st.latest_session;
  document.getElementById('metaLastWake').textContent = ls && ls.actual_woke_at
    ? fmt(ls.actual_woke_at) + '（' + (REASON_LABELS[ls.wake_reason] || ls.wake_reason) + '）'
    : '尚无记录';
  document.getElementById('metaBoot').textContent = fmt(st.system_boot_time);

  const planBox = document.getElementById('planBox');
  planBox.replaceChildren();
  const plan = st.active_plan;
  if (!plan) {
    planBox.appendChild(elText('div', '当前没有待执行的睡眠计划。'));
  } else {
    const srcTag = plan.source === 'default_schedule' ? '（每日默认作息）' : '';
    planBox.appendChild(elText('div', '状态：' + (STATUS_LABELS[plan.status] || plan.status) + srcTag));
    planBox.appendChild(elText('div', '计划入睡：' + fmt(plan.sleep_at)));
    planBox.appendChild(elText('div', '设定起床：' + (plan.requested_wake_at ? fmt(plan.requested_wake_at) : '未设（手动开机）')));
    planBox.appendChild(elText('div', '系统唤醒：' + (plan.effective_wake_at ? fmt(plan.effective_wake_at) : '未设')));
    if (plan.note) planBox.appendChild(elText('div', '备注：' + plan.note));
  }
  document.getElementById('cancelPlanBtn').disabled = !(plan && plan.status === 'scheduled');

  document.getElementById('fEnabled').checked = !!p.enabled;
  document.getElementById('fWinStart').value = p.window_start || '01:00';
  document.getElementById('fWinEnd').value = p.window_end || '09:00';
  document.getElementById('fDefSleep').value = p.default_sleep_time || '';
  document.getElementById('fDefWake').value = p.default_wake_time || '';
  document.getElementById('fDefWake').disabled = !document.getElementById('fDefSleep').value;
  document.getElementById('fMode').value = p.sleep_mode || 'sleep';
  document.getElementById('fAlarmLead').value = p.alarm_lead_minutes ?? 5;
  document.getElementById('fIdleSec').value = p.safety_idle_seconds ?? 180;
  document.getElementById('fRebootDays').value = p.periodic_reboot_days ?? 5;
  document.getElementById('fRebootEnabled').checked = !!p.periodic_reboot_enabled;
  document.getElementById('fRebootDays').disabled = !p.periodic_reboot_enabled;

  const r = st.readiness || {};
  const rg = document.getElementById('readinessGrid');
  rg.replaceChildren();
  const unattendText = (r.unattended_sleep_timeout_seconds === null || r.unattended_sleep_timeout_seconds === undefined)
    ? '未知'
    : (r.unattended_sleep_timeout_seconds === 0 ? '已关闭（不会自动回睡）' : r.unattended_sleep_timeout_seconds + ' 秒（建议设为 0）');
  const rows = [
    'S3 睡眠支持：' + (r.supports_s3_sleep ? '支持' : '不支持'),
    'S4 休眠支持：' + (r.supports_s4_hibernate ? '支持' : '不支持'),
    'RTC 唤醒定时器：' + (r.rtc_wake_policy || '未知'),
    '无人参与自动回睡：' + unattendText,
    '混合睡眠：' + (r.hybrid_sleep_enabled === null || r.hybrid_sleep_enabled === undefined ? '未知' : (r.hybrid_sleep_enabled ? '已开启' : '已关闭')),
    '跳过锁屏上滑：' + (r.no_lock_screen ? '已跳过' : '未跳过'),
    '自动登录桌面：' + (r.auto_admin_logon ? '已开启' : '未开启'),
    '可唤醒设备：' + (Array.isArray(r.wake_armed_devices) && r.wake_armed_devices.length ? r.wake_armed_devices.join('、') : '无'),
  ];
  for (const item of rows) rg.appendChild(elText('div', item));
  const notesEl = document.getElementById('readinessNotes');
  notesEl.replaceChildren();
  for (const n of (r.notes || [])) notesEl.appendChild(elText('li', n));
}

function renderHistory(items) {
  const box = document.getElementById('histList');
  box.replaceChildren();
  if (!items || !items.length) {
    box.appendChild(elText('div', '暂无睡眠与醒来记录。'));
    return;
  }
  for (const it of items) {
    const row = document.createElement('div');
    row.className = 'hist-item';
    const reason = REASON_LABELS[it.wake_reason] || it.wake_reason || '未完成';
    const mode = it.sleep_mode === 'sleep' ? 'S3 睡眠' : 'S4 休眠';
    row.appendChild(elText('strong', reason + ' · ' + mode + (it.reboot_triggered ? ' · 已触发真重启' : '')));
    row.appendChild(elText('div', '睡下：' + fmt(it.slept_at) + ' ｜ 原定起床：' + (it.requested_wake_at ? fmt(it.requested_wake_at) : '未设置') + ' ｜ 实际醒来：' + (it.actual_woke_at ? fmt(it.actual_woke_at) : '睡眠中')));
    box.appendChild(row);
  }
}

async function refreshAll() {
  try {
    const [st, hist] = await Promise.all([api('/api/status'), api('/api/history?limit=20')]);
    renderStatus(st);
    renderHistory(hist.items || []);
  } catch (e) {
    showBanner('读取失败：' + e.message, true);
  }
}

document.getElementById('fDefSleep').addEventListener('input', e => {
  const empty = !e.target.value;
  document.getElementById('fDefWake').disabled = empty;
  if (empty) document.getElementById('fDefWake').value = '';
});
document.getElementById('fRebootEnabled').addEventListener('change', e => {
  document.getElementById('fRebootDays').disabled = !e.target.checked;
});
document.getElementById('clrDefSleepBtn').addEventListener('click', () => {
  document.getElementById('fDefSleep').value = '';
  document.getElementById('fDefWake').value = '';
  document.getElementById('fDefWake').disabled = true;
});
document.getElementById('clrDefWakeBtn').addEventListener('click', () => {
  document.getElementById('fDefWake').value = '';
});
document.getElementById('refreshBtn').addEventListener('click', () => void refreshAll());

document.getElementById('savePolicyBtn').addEventListener('click', async () => {
  try {
    const defSleep = document.getElementById('fDefSleep').value || '';
    const defWake = defSleep ? (document.getElementById('fDefWake').value || '') : '';
    await api('/api/policy', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        enabled: document.getElementById('fEnabled').checked,
        window_start: document.getElementById('fWinStart').value,
        window_end: document.getElementById('fWinEnd').value,
        default_sleep_time: defSleep,
        default_wake_time: defWake,
        sleep_mode: document.getElementById('fMode').value,
        alarm_lead_minutes: Number(document.getElementById('fAlarmLead').value),
        safety_idle_seconds: Number(document.getElementById('fIdleSec').value),
        periodic_reboot_enabled: document.getElementById('fRebootEnabled').checked,
        periodic_reboot_days: Number(document.getElementById('fRebootDays').value),
      }),
    });
    showBanner('托管规则已保存');
    await refreshAll();
  } catch (e) {
    showBanner('保存失败：' + e.message, true);
  }
});

document.getElementById('saveScheduleBtn').addEventListener('click', async () => {
  try {
    const sleepAt = document.getElementById('sSleepAt').value.trim();
    const wakeAt = document.getElementById('sWakeAt').value.trim();
    const note = document.getElementById('sNote').value.trim();
    await api('/api/schedule', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        sleep_at: sleepAt,
        wake_at: wakeAt || null,
        note: note,
        source: 'web_ui',
      }),
    });
    showBanner('已登记单次睡眠计划');
    await refreshAll();
  } catch (e) {
    showBanner('排期失败：' + e.message, true);
  }
});

document.getElementById('cancelPlanBtn').addEventListener('click', async () => {
  try {
    await api('/api/schedule', { method: 'DELETE' });
    showBanner('已取消当前计划与唤醒定时器');
    await refreshAll();
  } catch (e) {
    showBanner('取消失败：' + e.message, true);
  }
});

document.getElementById('declineBtn').addEventListener('click', async () => {
  try {
    await api('/api/decline', { method: 'POST' });
    showBanner('已跳过本时段睡眠');
    await refreshAll();
  } catch (e) {
    showBanner('操作失败：' + e.message, true);
  }
});

void refreshAll();
</script>
</body>
</html>
"""


class _ServiceLoopThread:
    """Own a dedicated asyncio loop thread so service locks stay loop-affine."""

    def __init__(self, service: PowerManagementService, *, start_service: bool = True):
        self.service = service
        self._start_service = start_service
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._stop_called = False
        self._thread = threading.Thread(target=self._run, name="PowerUIServiceLoop", daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(timeout=5.0)
        if self._start_service and not self.service.running:
            self.run_coro(self.service.start())

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        self._loop.run_forever()

    def run_coro(self, coro, *, timeout: float = 15.0) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout)

    def stop(self) -> None:
        if self._stop_called:
            return
        self._stop_called = True
        if self._start_service and self.service.running:
            try:
                self.run_coro(self.service.stop(), timeout=5.0)
            except Exception:
                pass
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread.is_alive():
            self._thread.join(timeout=3.0)
        try:
            self._loop.close()
        except Exception:
            pass


class PowerUIHttpServer(ThreadingHTTPServer):
    """Loopback HTTP server hosting the built-in power settings UI."""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        service: PowerManagementService,
        *,
        start_service: bool = True,
    ):
        self.power_service = service
        self._runner: Optional[_ServiceLoopThread] = None
        if service._loop is not None and service._loop.is_running():
            self._external_loop = service._loop
        else:
            self._external_loop = None
            self._runner = _ServiceLoopThread(service, start_service=start_service)
            self._runner.start()
        super().__init__(server_address, _PowerUIHandler)

    def run_async(self, coro, *, timeout: float = 15.0) -> Any:
        if self._runner is not None:
            return self._runner.run_coro(coro, timeout=timeout)
        assert self._external_loop is not None
        return asyncio.run_coroutine_threadsafe(coro, self._external_loop).result(timeout=timeout)

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            if self._runner is not None:
                self._runner.stop()


class _PowerUIHandler(BaseHTTPRequestHandler):
    server: PowerUIHttpServer

    def log_message(self, format: str, *args: Any) -> None:  # pragma: no cover
        return

    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, status: int, html: str) -> None:
        raw = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0 or length > 65536:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        svc = self.server.power_service
        if parsed.path in ("/", "/index.html"):
            self._send_html(HTTPStatus.OK, _HTML_PAGE)
            return
        if parsed.path == "/api/status":
            status = self.server.run_async(svc.get_status())
            status["readiness"] = svc.inspect_readiness()
            self._send_json(HTTPStatus.OK, status)
            return
        if parsed.path == "/api/history":
            self._send_json(HTTPStatus.OK, {"items": svc.get_history(limit=30)})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"detail": "not_found"})

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        svc = self.server.power_service
        if parsed.path != "/api/policy":
            self._send_json(HTTPStatus.NOT_FOUND, {"detail": "not_found"})
            return
        try:
            body = self._read_json_body()
            if body.get("sleep_mode") is not None and body["sleep_mode"] not in {
                SleepMode.SLEEP.value,
                SleepMode.HIBERNATE.value,
            }:
                raise ValueError("invalid_sleep_mode")
            saved = svc.update_policy(body)
            default_res = self.server.run_async(svc.ensure_default_schedule())
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"detail": str(exc)})
            return
        self._send_json(HTTPStatus.OK, {"ok": True, "policy": saved.to_dict(), "default_schedule": default_res})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        svc = self.server.power_service
        if parsed.path == "/api/schedule":
            try:
                body = self._read_json_body()
                res = self.server.run_async(
                    svc.set_schedule(
                        str(body.get("sleep_at") or ""),
                        body.get("wake_at"),
                        note=str(body.get("note") or ""),
                        source=str(body.get("source") or "web_ui"),
                    )
                )
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"detail": str(exc)})
                return
            if not res.get("ok"):
                self._send_json(HTTPStatus.BAD_REQUEST, res)
                return
            self._send_json(HTTPStatus.OK, res)
            return
        if parsed.path == "/api/decline":
            res = self.server.run_async(svc.decline_current_window(reason="declined_from_ui"))
            self._send_json(HTTPStatus.OK, res)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"detail": "not_found"})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        svc = self.server.power_service
        if parsed.path == "/api/schedule":
            res = self.server.run_async(svc.cancel_schedule(reason="cancelled_from_ui"))
            self._send_json(HTTPStatus.OK, res)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"detail": "not_found"})


def create_ui_server(
    service: PowerManagementService,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    start_service: bool = True,
) -> PowerUIHttpServer:
    """Create a local HTTP server bound to ``service``."""
    return PowerUIHttpServer((host, int(port)), service, start_service=start_service)


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Local web settings UI for windows-power-mcp")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=_default_ui_port(), help="Port (default 8765)")
    parser.add_argument("--db", default="", help="Path to SQLite database (defaults to WINDOWS_POWER_MCP_DB)")
    parser.add_argument("--no-browser", action="store_true", help="Do not automatically open a browser tab")
    args = parser.parse_args(argv)

    db_path = Path(args.db) if args.db else default_db_path()
    store = PowerStore(db_path)
    store.initialize()
    service = PowerManagementService(
        store,
        enable_wake_monitor=False,
        busy_guard_provider=_windows_idle_guard,
    )
    server = create_ui_server(service, host=args.host, port=args.port, start_service=True)
    actual_host, actual_port = server.server_address[:2]
    url = f"http://{actual_host}:{actual_port}/"
    print(f"windows-power-mcp settings UI running at {url} (db={db_path})", flush=True)
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

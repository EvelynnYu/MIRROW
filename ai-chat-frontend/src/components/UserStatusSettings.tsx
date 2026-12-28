import { useEffect, useState } from 'react';
import { getApiBase } from '../config';
import DndSettingToggle from './DndSettingToggle';
import { showToast } from './Toast';

interface Props {
  userStatusMode: string;
  setUserStatusMode: (mode: string) => void;
}

export default function UserStatusSettings({ userStatusMode, setUserStatusMode }: Props) {
  const [savedThreshold, setSavedThreshold] = useState(4);
  const [thresholdInput, setThresholdInput] = useState('4');
  const [thresholdLoaded, setThresholdLoaded] = useState(false);

  useEffect(() => {
    let active = true;
    fetch(`${getApiBase()}/api/settings`)
      .then(res => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      })
      .then(data => {
        if (!active) return;
        const parsed = Number(data?.sleep_wake_threshold_hours);
        const value = Number.isFinite(parsed) && parsed >= 0.5 && parsed <= 12 ? parsed : 4;
        setSavedThreshold(value);
        setThresholdInput(String(value));
        setThresholdLoaded(true);
      })
      .catch(() => {
        if (active) setThresholdLoaded(true);
      });
    return () => { active = false; };
  }, []);

  const commitThreshold = async () => {
    const parsed = parseFloat(thresholdInput);
    if (!Number.isFinite(parsed) || parsed < 0.5 || parsed > 12) {
      setThresholdInput(String(savedThreshold));
      showToast('error', '请输入 0.5 到 12 之间的小时数');
      return;
    }
    if (parsed === savedThreshold) return;
    try {
      const res = await fetch(`${getApiBase()}/api/settings`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: 'sleep_wake_threshold_hours', value: parsed }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setSavedThreshold(parsed);
      setThresholdInput(String(parsed));
      showToast('success', '睡眠切出时长已保存');
    } catch {
      setThresholdInput(String(savedThreshold));
      showToast('error', '睡眠切出时长保存失败，请重试');
    }
  };

  return (
    <>
      <div className="settings-section">
        <h4>状态模式</h4>
        <label className="toggle">
          <input
            type="checkbox"
            checked={userStatusMode === 'manual'}
            onChange={async e => {
              const previousMode = userStatusMode;
              const mode = e.target.checked ? 'manual' : 'auto';
              setUserStatusMode(mode);
              try {
                const res = await fetch(`${getApiBase()}/api/settings`, {
                  method: 'POST',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({ key: 'user_status_mode', value: mode }),
                });
                if (!res.ok) throw new Error(`HTTP ${res.status}`);
                showToast('success', mode === 'manual' ? '已切至手动模式' : '已切至自动模式');
              } catch {
                setUserStatusMode(previousMode);
                showToast('error', '状态模式保存失败，请重试');
              }
            }}
          />
          <span className="toggle-slider"></span>
          手动模式（完整9状态，MIRROW原生体验）
        </label>
        <p className="help-text">
          自动模式（默认）：只暴露游戏/外出/睡眠/未知——100%铁证自动切换，简洁省心。<br/>
          手动模式：全部9个状态细分（含写代码/洗澡/吃饭/小憩），自动切换照样跑，分类更细。
        </p>
      </div>

      <div className="settings-section">
        <h4>睡眠切出</h4>
        <label style={{ display: 'block', marginTop: '0.5rem' }}>
          <span>睡够多少小时后发消息/玩手机才切出: </span>
          <input
            type="number"
            min="0.5" max="12" step="0.5"
            value={thresholdInput}
            disabled={!thresholdLoaded}
            style={{ width: '5rem', marginLeft: '0.5rem' }}
            onChange={e => setThresholdInput(e.target.value)}
            onBlur={() => { void commitThreshold(); }}
            onKeyDown={e => {
              if (e.key === 'Enter') {
                e.currentTarget.blur();
              }
            }}
          />
          <span style={{ marginLeft: '0.3rem', color: '#888' }}>小时 (默认4)</span>
        </label>
        <p className="help-text">
          睡眠期间，前端启动即切出；发消息或手机连续活动15分钟，需睡够此时间后才切出。
        </p>
      </div>

      <div className="settings-section">
        <h4>手动勿扰</h4>
        <DndSettingToggle />
        <p className="help-text">
          一刀压制 AI 的所有主动出声：哨兵提醒、漫想推送、状态切换表达全部暂停。
        </p>
      </div>
    </>
  );
}

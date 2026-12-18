import { useState } from 'react';
import { showToast } from './Toast';
import { useMainChatModel } from '../hooks/useMainChatModel';
import type { MainChatModelProfile } from '../hooks/useMainChatModel';
import MainChatSourceDialog, { mainChatSourceLabel } from './MainChatSourceDialog';

export default function MainChatModelSettings() {
  const { state, switching, switchProfile, loadError, retry } = useMainChatModel();
  const [openGroup, setOpenGroup] = useState<string | null>(null);
  const groups = new Map<string, { label: string; profiles: MainChatModelProfile[] }>();
  state?.profiles.forEach(profile => {
    const id = profile.group_id || profile.id;
    if (!groups.has(id)) groups.set(id, { label: profile.group_label || profile.label, profiles: [] });
    groups.get(id)!.profiles.push(profile);
  });
  const active = state?.profiles.find(profile => profile.id === state.active_profile_id);
  const opened = openGroup ? groups.get(openGroup) : null;

  const confirmSource = async (profile: MainChatModelProfile) => {
    if (profile.id === state?.active_profile_id) return;
    await switchProfile(profile.id);
    showToast('success', `主聊天已切到 ${profile.group_label || profile.label} · ${mainChatSourceLabel(profile)}`);
  };

  const choose = async (profileId: string, label: string) => {
    if (profileId === state?.active_profile_id || switching) return;
    try {
      await switchProfile(profileId);
      showToast('success', `主聊天已切到 ${label}`);
    } catch (error) {
      showToast('error', error instanceof Error ? error.message : '切换主聊天模型失败');
    }
  };

  const families = new Map<string, typeof groups>(['Gemini', 'OpenAI', 'DeepSeek', 'GLM', '其他'].map(name => [name, new Map()]));
  for (const [id, group] of groups) {
    const family = id.includes('gemini') ? 'Gemini' : id.includes('gpt') ? 'OpenAI'
      : id.includes('deepseek') ? 'DeepSeek' : id.includes('glm') ? 'GLM' : '其他';
    families.get(family)!.set(id, group);
  }

  return (
    <div className="main-model-picker">
      <h4>主聊天大脑</h4>
      {!state && <p role="status">{loadError || '正在读取模型…'} {loadError && <button onClick={() => void retry()}>重试</button>}</p>}
      {Array.from(families, ([family, models]) => models.size > 0 && (
        <section key={family} className="main-family">
          <h5>{family}</h5>
          <div className="main-family-grid">
            {Array.from(models, ([id, group]) => {
              const selected = active && group.profiles.some(p => p.id === active.id);
              const sources = [...new Set(group.profiles.map(p => (p.source_label || p.label).split(' · ')[0]))];
              const profile = group.profiles[0];
              return <button key={id} type="button" className="main-family-model"
                aria-pressed={!!selected} disabled={switching || !group.profiles.some(p => p.available)}
                aria-haspopup={group.profiles.length > 1 ? 'dialog' : undefined}
                onClick={() => group.profiles.length > 1 ? setOpenGroup(id) : void choose(profile.id, group.label)}>
                <strong>{group.label}</strong>
                <small>{selected ? mainChatSourceLabel(active) : sources.join(' / ')}</small>
              </button>;
            })}
          </div>
        </section>
      ))}
      {opened && state && <MainChatSourceDialog label={opened.label} profiles={opened.profiles}
        activeId={state.active_profile_id} switching={switching} onConfirm={confirmSource} onClose={() => setOpenGroup(null)} />}
    </div>
  );
}

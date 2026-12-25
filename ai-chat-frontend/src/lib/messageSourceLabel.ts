import type { Message } from '../types';

/** Format the receipt attached to this reply, even after the active route changes. */
export function messageSourceLabel(source: Message['modelSource']): string {
  if (!source?.model?.trim()) return '';
  const raw = source.model.trim();
  const alias = raw.match(/^[逆正]\[([^\]-]+)[^\]]*\]|^「([^」]+)」/u);
  const pool = alias?.[1] || alias?.[2];
  const model = (source.model_name ?? raw.slice(alias?.[0].length ?? 0))
    .replace(/^google\//i, '')
    .replace(/-(high-ci|high|low|thinking)$/i, '');
  if (!model) return '';
  const codename = /^gemini-(?:4-)?(argon|carbon|hydrogen|neon|oxygen|helium)$/i.exec(model);
  const name = codename
    ? 'Gemini ' + codename[1][0].toUpperCase() + codename[1].slice(1).toLowerCase()
    : model.replace(/^gemini-(\d[\d.]*)-flash$/i, 'Gemini $1 Flash');
  const station = source.station_id === 'google_vertex_official' ? 'Google Vertex 赠金'
    : source.station_id === 'google_aistudio_official' ? 'Google AI Studio 赠金'
    : source.station_id === 'deepseek_direct' ? 'DeepSeek 官方'
    : source.station_name;
  const provider = station && pool ? station + ' ' + pool : station;
  return [provider, name].filter(Boolean).join(' · ');
}

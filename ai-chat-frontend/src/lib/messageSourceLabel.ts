import type { Message } from '../types';

/** Format the receipt attached to this reply, even after the active route changes. */
export function messageSourceLabel(source: Message['modelSource']): string {
  if (!source?.model?.trim()) return '';
  const model = (source.model_name ?? source.model.trim()).replace(/-(high-ci|high|low|thinking)$/i, '');
  if (!model) return '';
  const name = model.replace(/^gemini-(\d[\d.]*)-flash$/i, 'Gemini $1 Flash');
  return [source.station_name, name].filter(Boolean).join(' · ');
}

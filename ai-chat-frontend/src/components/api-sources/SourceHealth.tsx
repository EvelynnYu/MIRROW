import { useEffect, useState } from 'react';
import { apiRequest } from './apiSourcesApi';

type SourceRow = { source_id: string; station_id: string; station_name: string; model: string; available: boolean; reason?: string; last_ok_at: string | null; last_error_at: string | null; last_error_code: string };

export default function SourceHealth({ revision }: { revision: string }) {
  const [rows, setRows] = useState<SourceRow[]>([]);
  useEffect(() => { void apiRequest<{ sources: SourceRow[] }>('health').then(result => setRows(result.sources)).catch(() => {}); }, [revision]);
  const unavailable = rows.filter(row => !row.available);
  const reasonLabels:Record<string,string>={source_disabled:'来源已停用',api_key_not_configured:'未配置密钥',source_incomplete:'来源配置不完整'};
  if (!rows.length) return null;
  return <details className="api-task-category" open><summary><strong>API 连接状态</strong></summary><p className="api-footnote">显示最近真实业务调用，不自动发送模型请求。历史成功不等于当前在线；凭证只在后端 .env 或对应登录文件中核对。</p>
    {unavailable.length > 0 && <p className="api-footnote">当前有 {unavailable.length} 个来源未就绪：{unavailable.map(row => `${row.station_name} · ${row.model}（${reasonLabels[row.reason||'']||'配置待补齐'}）`).join('；')}</p>}</details>;
}

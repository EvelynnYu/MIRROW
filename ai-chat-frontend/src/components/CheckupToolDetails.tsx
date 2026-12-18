import type { ToolCallRecord } from '../types';
import { getApiBase } from '../config';

type Props = {
  toolCall: ToolCallRecord;
  onOpenImage: (src: string, filename: string, description?: string) => void;
};

/** One immediate tool event owns its per-source results and capture links. */
export default function CheckupToolDetails({ toolCall, onOpenImage }: Props) {
  const items = toolCall.extra_data?.checkup?.items;
  const sources: Record<string, any>[] = Array.isArray(items) ? items.filter(item => item && typeof item === 'object') : [];
  const labels: Record<string, string> = { success: '成功', partial: '部分结果', failure: '失败', skipped: '未执行' };
  return <div className="checkup-observation-details">
    {sources.map((item, index) => {
      const attachment = item.attachment;
      const url = typeof attachment?.url === 'string' && attachment.url.startsWith('/static/sensory_captures/')
        ? `${getApiBase()}${attachment.url}` : '';
      return <section className="checkup-observation-item" key={index}>
        <div className="checkup-tool-header">
          <strong>{item.description || item.tool}</strong>
          <span className={`checkup-status checkup-status-${item.status || 'partial'}`}>{labels[item.status] || '未确认'}</span>
        </div>
        <div className="checkup-tool-result">{item.result || item.error || '未取得可确认的信息'}</div>
        {url && <button type="button" className="eyes-tool-image" onClick={() => onOpenImage(url, attachment.filename || '感知快照', item.description || '原始画面')}>
          <img src={url} loading="lazy" alt={item.description || '查岗原图'} /><span>查看原图</span>
        </button>}
      </section>;
    })}
    {!sources.length && <p>{toolCall.result || toolCall.error || '本次未取得感官回执。'}</p>}
  </div>;
}

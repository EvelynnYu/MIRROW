import { useEffect, useState } from 'react';
import { confirmDialog } from '../components/ConfirmDialog';
import CognitionReader from '../components/CognitionReader';
import CognitionMaintenance from '../components/CognitionMaintenance';
import CognitionProfile from '../components/CognitionProfile';
import EntityNamesEditor from '../components/EntityNamesEditor';
import VoiceIdentityEnrollment from '../components/VoiceIdentityEnrollment';
import CognitionInterests from '../components/CognitionInterests';
import BodyKnowledge from '../components/BodyKnowledge';
import { cognitionPendingCounts } from '../components/cognitionApi';
import {useCognitionUnread} from '../hooks/useCognitionUnread';
import '../components/CognitionPanel.css';
import './CognitionReading.css';

export type CognitionBook = 'self' | 'other' | 'world';
const books: Record<CognitionBook, string> = { self: '自我书', other: '他者书', world: '世界书' };

export default function CognitionPage({ initialBook = 'self', initialSection = 'content', initialEntry = '', onBack, onMachineLife }: {
  initialBook?: CognitionBook; initialSection?: string; initialEntry?: string; onBack: () => void; onMachineLife?: () => void;
}) {
  const [book, setBook] = useState<CognitionBook>(initialBook);
  const unread = useCognitionUnread();
  const [section, setSection] = useState(['legacy','feedback','tools','suggestions'].includes(initialSection) ? 'updates' : initialSection);
  const [dirty, setDirty] = useState(false);
  const [sourceEntry, setSourceEntry] = useState(initialEntry);
  useEffect(() => {
    setBook(initialBook);
    setSection(['legacy','feedback','tools','suggestions'].includes(initialSection) ? 'updates' : initialSection);
    setSourceEntry(initialEntry || '');
  }, [initialBook, initialSection, initialEntry]);
  const [pending, setPending] = useState<Record<string, number> | null>(null);
  useEffect(() => {
    if (book !== 'world') return;
    let active = true;
    cognitionPendingCounts().then(data => {
      if (active) setPending(data.complete ? data.counts : null);
    }).catch(() => { if (active) setPending(null); });
    return () => { active = false; };
  }, [section, book]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => { if (dirty) { event.preventDefault(); event.returnValue = ''; } };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);
  const navigate = async (action: () => void) => {
    if (dirty && !(await confirmDialog({ title: '放弃未保存输入', message: '离开会放弃尚未保存的输入，继续？', confirmText: '离开', danger: true }))) return;
    setDirty(false); action();
  };
  return <main className={`cognition-page reading-page${section === 'profile' ? ' profile-view' : ''}`} aria-label="认知书">
    <div className="cognition-panel">
      <header className="reading-header"><button className="btn-secondary" onClick={() => navigate(onBack)}>← 返回</button><div><h2>认知书</h2></div>{book === 'world' && <button className="reading-pending" onClick={() => navigate(() => setSection('pending'))}>待确认{pending ? (pending[book] ? ` · ${pending[book]}` : '') : ' · —'}</button>}</header>
      <nav aria-label="认知书籍">
        {Object.entries(books).map(([id, label]) => (
          <button key={id} aria-pressed={section !== 'profile' && book === id} onClick={() => navigate(() => { setBook(id as CognitionBook); setSourceEntry(''); setSection('content'); })}>
            {label}{!!unread[id] && <span className="cognition-unread-dot" aria-label={`${unread[id]} 条未读更新`}>●</span>}
          </button>
        ))}
        <button key="profile" aria-pressed={section === 'profile'} onClick={() => navigate(() => setSection('profile'))}>人物画像</button>
      </nav>
      <div className="reading-toolbar">
        {section === 'profile' ? <span>人物画像 · 时光演变</span> : (section !== 'content' ? <button onClick={() => navigate(() => setSection('content'))}>← 返回书页</button> : <span>{books[book]}</span>)}
        {section !== 'profile' && (
          <div className="reading-utilities">
            {book === 'other' && <button onClick={() => navigate(() => setSection('names'))}>人物称呼</button>}
            {book === 'other' && <button onClick={() => navigate(() => setSection('voice'))}>声纹录入</button>}
            {book === 'self' && <button onClick={() => navigate(() => setSection('interests'))}>兴趣爱好</button>}
            {book === 'self' && <button aria-pressed={section === 'body'} onClick={() => navigate(() => setSection('body'))}>我的身体</button>}
          </div>
        )}
      </div>
      <div className="reading-content" key={`${book}-${section}`}>
        {section === 'body' && book === 'self' && <BodyKnowledge />}
        {section === 'profile' && <CognitionProfile initialSubject={book === 'self' ? 'k' : 'human'} onOpenSource={source => navigate(() => {
          setBook(source.domain); setSourceEntry(source.name); setSection('content');
        })} />}
        {section === 'names' && book === 'other' && <EntityNamesEditor onDirtyChange={setDirty} />}
        {section === 'voice' && book === 'other' && <VoiceIdentityEnrollment />}
        {section === 'content' && <CognitionReader book={book} initialEntry={sourceEntry} onDirtyChange={setDirty} />}
        {section === 'interests' && book === 'self' && <>
          {onMachineLife && <div className="reading-toolbar"><span>兴趣认识来自 AI 的真实体验；存档和播放记录仍在机生活。</span><button onClick={() => navigate(onMachineLife)}>前往机生活</button></div>}
          <CognitionInterests onDirtyChange={setDirty} navigate={navigate} />
        </>}
        {(section === 'pending' || section === 'updates') && <CognitionMaintenance domainFilter={book} initialFilter={section === 'pending' ? (book === 'world' ? 'observing' : 'pending') : 'all'} />}
      </div>
      {section !== 'updates' && <footer className="book-footer"><button onClick={() => navigate(() => setSection('updates'))}>{book === 'world' ? '世界书演变记录' : '全书更新记录'}</button></footer>}
    </div>
  </main>;
}

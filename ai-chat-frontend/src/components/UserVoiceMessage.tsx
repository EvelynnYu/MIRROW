import { useEffect, useState } from 'react';
import { SingleVoicePlayer } from './VoicePlayer';
import { getApiBase } from '../config';
import type { VoiceAttachment } from '../types';

export default function UserVoiceMessage({ voice, content }: { voice: VoiceAttachment; content: string }) {
  const [transcript, setTranscript] = useState({ text: voice.text, status: voice.transcription_status });
  useEffect(() => {
    setTranscript({ text: voice.text, status: voice.transcription_status });
    if (!voice.transcription_id || voice.transcription_status !== 'pending') return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    const poll = async () => {
      try {
        const response = await fetch(`${getApiBase()}/api/voice/transcription/${encodeURIComponent(voice.transcription_id!)}`, { signal: controller.signal });
        if (response.ok) {
          const result = await response.json();
          if (cancelled) return;
          setTranscript(result);
          if (result.status !== 'pending') return;
        }
      } catch { /* Network loss retains the recording and reconnects later. */ }
      if (!cancelled) timer = setTimeout(poll, 2500);
    };
    void poll();
    return () => { cancelled = true; clearTimeout(timer); controller.abort(); };
  }, [voice.path, voice.text, voice.transcription_id, voice.transcription_status]);
  const pending = transcript.status === 'pending';
  const failed = transcript.status === 'empty' || transcript.status === 'failed';
  const editedText = content && content !== '🔈 语音消息' && content !== voice.text ? content : '';
  return <div className="user-voice-wrap">
    {voice.tone && <span className="user-voice-tone">{voice.tone}</span>}
    <SingleVoicePlayer voicePath={voice.path} voiceText={editedText || (pending || failed ? '' : transcript.text || content)} />
    {pending && <small>后台转写中，录音已上传</small>}
    {failed && <small>{transcript.status === 'empty' ? '未识别出文字' : '转写失败'}，原录音已保留</small>}
  </div>;
}

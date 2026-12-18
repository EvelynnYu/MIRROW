import { getApiBase } from '../config';

type MobileToolResult = { success?: boolean; content?: string };
type MobileTool = { execute(args: { tool: string; params: string }): Promise<MobileToolResult> };
type CapacitorWindow = Window & { Capacitor?: { Plugins?: { MobileTool?: MobileTool } } };

function extensionForMime(mime: string): string {
  if (mime === 'image/jpeg') return 'jpg';
  if (mime === 'image/webp') return 'webp';
  if (mime === 'image/gif') return 'gif';
  return 'png';
}

function safeFilename(source: string | undefined, mime: string): string {
  const fallback = `MIRROW_${new Date().toISOString().replace(/[-:]/g, '').replace(/\..+/, '')}`;
  let name = source || '';
  try {
    if (!name) name = new URL(source || '', window.location.href).pathname.split('/').pop() || '';
  } catch { /* use fallback */ }
  name = (name || fallback)
    .replace(/[\\/:*?"<>|]/g, '_')
    .split('')
    .map(char => char.charCodeAt(0) < 32 ? '_' : char)
    .join('')
    .slice(0, 120);
  if (!/\.(png|jpe?g|webp|gif)$/i.test(name)) name += `.${extensionForMime(mime)}`;
  return name;
}

function blobAsDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(reader.error || new Error('读取图片失败'));
    reader.readAsDataURL(blob);
  });
}

function dataUrlAsBlob(dataUrl: string): Blob {
  const match = /^data:(image\/(?:png|jpeg|webp|gif));base64,([A-Za-z0-9+/=\s]+)$/i.exec(dataUrl);
  if (!match) throw new Error('历史图片数据格式无法识别');
  const binary = window.atob(match[2].replace(/\s/g, ''));
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index++) bytes[index] = binary.charCodeAt(index);
  return new Blob([bytes], { type: match[1].toLowerCase() });
}

async function readImageBlob(src: string): Promise<Blob> {
  // Older MIRROW tool records embedded screenshots as data URLs. Android
  // WebView can render them in <img> but fetch(data:) is not reliable.
  if (src.startsWith('data:')) return dataUrlAsBlob(src);
  try {
    const url = new URL(src, window.location.href);
    if (url.pathname.startsWith('/static/generated_images/') || url.pathname.startsWith('/static/chat_images/')) {
      const response = await fetch(`${getApiBase()}/api/local-images/data?path=${encodeURIComponent(url.pathname)}`);
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || `读取历史图片失败（${response.status}）`);
      if (typeof body.data_url !== 'string') throw new Error('历史图片读取接口未返回图片数据');
      return dataUrlAsBlob(body.data_url);
    }
  } catch (cause) {
    if (cause instanceof Error && !cause.message.includes('Invalid URL')) throw cause;
  }
  const response = await fetch(src);
  if (!response.ok) throw new Error(`读取图片失败（${response.status}）`);
  return response.blob();
}

export async function saveOriginalImage(src:string, filename?:string) {
  const blob = await readImageBlob(src);
  if (!blob.type.startsWith('image/')) throw new Error('返回内容不是图片');
  const finalName = safeFilename(filename, blob.type);
  const mobileTool = (window as CapacitorWindow).Capacitor?.Plugins?.MobileTool;
  if (mobileTool) {
    const dataUrl = await blobAsDataUrl(blob);
    const result = await mobileTool.execute({
      tool: 'save_image',
      params: JSON.stringify({ data_url: dataUrl, filename: finalName }),
    });
    if (!result?.success) throw new Error(result?.content || '保存到相册失败');
  } else {
    const objectUrl = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = finalName;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  }
}

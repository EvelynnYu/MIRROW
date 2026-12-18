import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { saveOriginalImage } from '../lib/saveOriginalImage';
import './ImageLightbox.css';

export type LightboxImage = { src: string; caption?:string; filename?: string; alt?: string; prompt?: string; date?: string; category?: string };

type ImageLightboxProps = {
  src: string;
  filename?: string;
  alt?: string;
  images?: LightboxImage[];
  initialIndex?: number;
  onClose: () => void;
  onLocateMessage?: () => void;
  galleryCategory?: 'daily' | 'night' | 'other' | 'unknown';
  onGalleryCategoryChange?: (category: 'daily' | 'night' | 'other', index: number) => void;
  onDeleteVersion?: (index: number) => void;
  galleryCategorySaving?: boolean;
  galleryCategoryError?: string;
};

export default function ImageLightbox({
  src,
  filename,
  alt = '图片预览',
  images,
  initialIndex = 0,
  onClose,
  onLocateMessage,
  galleryCategory,
  onGalleryCategoryChange,
  onDeleteVersion,
  galleryCategorySaving = false,
  galleryCategoryError = '',
}: ImageLightboxProps) {
  const [status, setStatus] = useState<'idle' | 'saving' | 'saved' | 'failed'>('idle');
  const [error, setError] = useState('');
  const [index, setIndex] = useState(initialIndex);
  const touchStart = useRef<{ x: number; y: number } | null>(null);
  const imageCount = images?.length || 1;
  const visibleIndex = Math.min(index, imageCount - 1);
  const currentImage = images?.[visibleIndex] || { src, filename, alt };
  const currentSrc = currentImage.src;
  const displayName = useMemo(() => currentImage.filename || currentSrc.split(/[?#]/, 1)[0].split('/').pop() || '', [currentImage.filename, currentSrc]);

  useEffect(() => { setIndex(initialIndex); }, [src, initialIndex]);

  const moveImage = (direction: number) => {
    setIndex(current => Math.max(0, Math.min(imageCount - 1, current + direction)));
    setStatus('idle');
    setError('');
  };

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
      if (imageCount > 1 && event.key === 'ArrowLeft') {
        event.preventDefault();
        setIndex(current => Math.max(0, current - 1));
        setStatus('idle');
        setError('');
      }
      if (imageCount > 1 && event.key === 'ArrowRight') {
        event.preventDefault();
        setIndex(current => Math.min(imageCount - 1, current + 1));
        setStatus('idle');
        setError('');
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, imageCount]);

  const saveImage = async () => {
    if (status === 'saving') return;
    setStatus('saving');
    setError('');
    try {
      await saveOriginalImage(currentSrc, displayName);
      setStatus('saved');
      window.setTimeout(() => setStatus('idle'), 1800);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存图片失败');
      setStatus('failed');
    }
  };

  return createPortal(
    <div className="image-lightbox-overlay" role="dialog" aria-modal="true" aria-label="图片预览" onClick={onClose}>
      <header className="image-lightbox-header" onClick={event => event.stopPropagation()}>
        {currentImage.caption && <span className="image-lightbox-caption">{currentImage.caption}</span>}
        {imageCount > 1 ? <div className="image-lightbox-counter">{index + 1} / {imageCount}</div> : !currentImage.caption && <span>图片预览</span>}
        <button type="button" className="image-lightbox-close" onClick={onClose} aria-label="关闭图片预览">×</button>
      </header>
      <div className="image-lightbox-stage" onClick={event => event.stopPropagation()}
        onTouchStart={event => { touchStart.current = { x: event.touches[0].clientX, y: event.touches[0].clientY }; }}
        onTouchEnd={event => {
          const start = touchStart.current;
          touchStart.current = null;
          if (!start || imageCount < 2) return;
          const dx = event.changedTouches[0].clientX - start.x;
          const dy = event.changedTouches[0].clientY - start.y;
          if (Math.abs(dx) > 45 && Math.abs(dx) > Math.abs(dy) * 1.2) moveImage(dx < 0 ? 1 : -1);
        }}>
        {imageCount > 1 && index > 0 && <button type="button" className="image-lightbox-nav previous" onClick={() => moveImage(-1)} aria-label="上一张图片">‹</button>}
        <img src={currentSrc} alt={currentImage.alt || alt} className="image-lightbox-img" />
        {imageCount > 1 && index < imageCount - 1 && <button type="button" className="image-lightbox-nav next" onClick={() => moveImage(1)} aria-label="下一张图片">›</button>}
      </div>
      <div className="image-lightbox-toolbar" onClick={event => event.stopPropagation()}>
        <div className="image-lightbox-actions">
          <button type="button" className="image-lightbox-download" onClick={saveImage} disabled={status === 'saving'}>
            {status === 'saving' ? '保存中…' : status === 'saved' ? '已保存到相册 ✓' : '↓ 保存图片'}
          </button>
          {onLocateMessage && (
            <button type="button" className="image-lightbox-locate" onClick={onLocateMessage}>
              ↗ 定位到消息
            </button>
          )}
        </div>
        <div className="image-lightbox-details">
        {onDeleteVersion && <button type="button" className="album-delete-version" disabled={galleryCategorySaving} onClick={()=>onDeleteVersion(visibleIndex)}>删除这张图</button>}
        {onGalleryCategoryChange && (
          <div className="image-lightbox-category-wrap">
            <span>相册分类</span>
            <div className="image-lightbox-category" role="group" aria-label="切换相册分类">
              <button
                type="button"
                className={(currentImage.category || galleryCategory) === 'daily' ? 'active' : ''}
                disabled={galleryCategorySaving}
                onClick={() => onGalleryCategoryChange('daily',visibleIndex)}
              >日常</button>
              <button
                type="button"
                className={(currentImage.category || galleryCategory) === 'night' ? 'active night' : ''}
                disabled={galleryCategorySaving}
                onClick={() => onGalleryCategoryChange('night',visibleIndex)}
              >成人</button>
              <button type="button" className={(currentImage.category || galleryCategory) === 'other' ? 'active' : ''}
                disabled={galleryCategorySaving} onClick={() => onGalleryCategoryChange('other',visibleIndex)}>其他图</button>
            </div>
          </div>
        )}
        {galleryCategoryError && <span className="image-lightbox-error" role="alert">{galleryCategoryError}</span>}
        {status === 'failed' && <span className="image-lightbox-error" role="alert">{error}</span>}
        </div>
      </div>
    </div>, document.body
  );
}

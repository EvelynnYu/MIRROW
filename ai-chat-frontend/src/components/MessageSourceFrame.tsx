import { useEffect, useRef, useState, type ReactNode } from 'react';

export default function MessageSourceFrame({ children, label }: { children: ReactNode; label: string }) {
  const row = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const closeOutside = (event: MouseEvent) => {
      if (!row.current?.contains(event.target as Node)) setOpen(false);
    };
    // Wait for click: changing a row's height on touch-down can move the
    // next card out from under the finger before its native tap finishes.
    document.addEventListener('click', closeOutside, true);
    return () => document.removeEventListener('click', closeOutside, true);
  }, [open]);

  return (
    <div ref={row} className={`message-source-row${open ? ' has-source-label' : ''}`} tabIndex={0}
      onClickCapture={event => { if (row.current?.contains(event.target as Node)) setOpen(true); }}
      onKeyDown={event => {
        if (event.key === 'Escape') setOpen(false);
        if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) {
          event.preventDefault();
          setOpen(true);
        }
      }}>
      {children}
      {open && <small className="model-source-label">{label}</small>}
    </div>
  );
}

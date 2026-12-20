import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Button, Spin } from 'antd';
import { FilePdfOutlined } from '@ant-design/icons';
import { groupResults } from '../TaskResults';
import { resolveChatImagePath } from '../ChatImagePreviewUtils';
import { loadArtifactPreview } from '../ArtifactPreviewUtils';
import type { ExecutionActionOutputFile as Output } from '../BioLabTypes';

const name = (file: Output) => file.name || file.path.split(/[\\/]/).pop() || file.path;
const pageSize = 6;

function Thumbnail({ path, base }: { path: string; base: string }) {
  const box = useRef<HTMLSpanElement>(null);
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      if (!path || /^([a-z]+:)?\/\//i.test(path)) { setUrl(''); return; }
      try {
        const data = await loadArtifactPreview(path, base, controller.signal);
        if (!controller.signal.aborted) setUrl(data.thumbnailUrl || data.imgResult || '');
      } catch {
        if (!controller.signal.aborted) setUrl('');
      }
    };
    const observer = box.current && typeof IntersectionObserver !== 'undefined'
      ? new IntersectionObserver(entries => {
        if (entries.some(e => e.isIntersecting)) {
          observer?.disconnect();
          void load();
        }
      }, { rootMargin: '120px' }) : null;
    if (observer && box.current) observer.observe(box.current);
    else void load();
    return () => { observer?.disconnect(); controller.abort(); };
  }, [base, path]);
  return <span className="task-result-image" ref={box}>
    {url === null ? <Spin size="small" /> : url
      ? <img loading="lazy" decoding="async" src={url} alt="" onError={() => setUrl('')} />
      : <span>Open full preview</span>}
  </span>;
}

export default function TaskResultGallery({ files, folder, base, open, row }: {
  files: Output[]; folder: string; base: string; open?: (file: Output) => void;
  row: (file: Output) => React.ReactNode;
}) {
  const { figures, reports, tables, scripts } = useMemo(() => groupResults(files), [files]);
  const [limit, setLimit] = useState(pageSize);
  const groups: [string, Output[]][] = [['Reports', reports], ['Tables', tables], ['Scripts', scripts]];
  return <>
    {figures.length > 0 && <section className="task-result-gallery" aria-label="Figures">
      <strong>Figures · {figures.length}</strong>
      <div className="task-result-grid">
        {figures.slice(0, limit).map(({ image, pdf }) => {
          const file = image || pdf!;
          return <div key={file.path} className="task-result-tile">
            <button type="button" title={file.path} disabled={!open} onClick={() => open?.(file)}>
              {image ? <Thumbnail path={resolveChatImagePath(file.path, folder)} base={base} />
                : <span className="task-result-image"><FilePdfOutlined /> PDF</span>}
              <span className="task-result-name">{name(file)}</span>
            </button>
            {image && pdf && <button type="button" className="task-result-pdf" aria-label={'Open ' + name(pdf)}
              title={pdf.path} disabled={!open} onClick={() => open?.(pdf)}>PDF</button>}
          </div>;
        })}
      </div>
      {figures.length > limit && <Button size="small" type="link" onClick={() => setLimit(n => n + pageSize)}>
        Show more figures ({figures.length - limit} remaining)
      </Button>}
    </section>}
    {groups.map(([title, items]) => items.length > 0 && <details key={title} className="task-result-files">
      <summary>{title} · {items.length}</summary>
      {items.slice(0, 20).map(row)}
      {items.length > 20 && <small>Open All files to browse the complete list.</small>}
    </details>)}
  </>;
}

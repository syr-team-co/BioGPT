import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Button, Input, Modal } from 'antd';
import type { InputRef } from 'antd';
import { SearchOutlined } from '@ant-design/icons';
import type { StrategyPlan, WorkerProfile } from '../BioLabTypes';
import { findOnCanvas, SearchHit } from '../WorkspaceSearch';

type Props = {
  project: string;
  base: string;
  plan?: StrategyPlan | null;
  onChat: (worker: WorkerProfile) => void;
  onPreview: (path: string) => void;
};

export default function WorkspaceSearch({ project, base, plan, onChat, onPreview }: Props) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState('');
  const [active, setActive] = useState(0);
  const [files, setFiles] = useState<{ query: string; hits: SearchHit[]; failed?: boolean }>();
  const field = useRef<InputRef>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const query = text.trim();
  const request = open && query.length >= 2;
  const current = request && files?.query === query ? files : undefined;
  const local = useMemo(() => open ? findOnCanvas(plan, query) : [], [open, plan, query]);
  const hits = [...local, ...(current?.hits || [])];
  const index = Math.max(0, Math.min(active, hits.length - 1));

  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 'k' ||
          event.altKey || event.shiftKey || event.isComposing || event.defaultPrevented) return;
      if (!trigger.current?.getClientRects().length) return;
      if (!open && document.querySelector('.ant-modal-wrap:not([style*="display: none"]), .ant-drawer-open')) return;
      event.preventDefault();
      setOpen(true);
      field.current?.select();
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [open]);

  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const params = new URLSearchParams({ project_path: project, q: query });
        const response = await fetch(base + '/api/files/workspace-search?' + params, { signal: controller.signal });
        const payload = await response.json();
        if (!response.ok || !Array.isArray(payload.data?.items)) throw new Error();
        const hits = payload.data.items.map(({ path, kind }: { path: string; kind: string }) => ({
          kind: kind === 'Figure' ? 'Figure' : 'File', title: path.split('/').pop() || path, detail: path,
        }));
        if (!controller.signal.aborted) setFiles({ query, hits });
      } catch {
        if (!controller.signal.aborted) setFiles({ query, hits: [], failed: true });
      }
    }, 220);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [base, project, query, request]);

  useEffect(() => {
    list.current?.children[index]?.scrollIntoView({ block: 'nearest' });
  }, [index, open, query]);

  const close = () => { setOpen(false); setText(''); setActive(0); setFiles(undefined); };
  const choose = (hit?: SearchHit) => {
    if (!hit) return;
    close();
    if (hit.kind === 'Task') {
      window.dispatchEvent(new CustomEvent('biogpt:focus-task', { detail: { project, id: hit.id } }));
    } else if (hit.kind === 'Specialist') onChat(hit.worker);
    else onPreview(hit.detail);
  };

  return <>
    <Button ref={trigger} data-bio-help="canvas.find" size="small" icon={<SearchOutlined />} onClick={() => setOpen(true)}
      className="workspace-search-button" aria-keyshortcuts="Control+k Meta+k" title="Find in project (Ctrl / ⌘ K)">
      Find <kbd>Ctrl K</kbd>
    </Button>
    <Modal open={open} title="Find in this project" onCancel={close} footer={null} width={640}
      afterOpenChange={visible => { if (visible) field.current?.focus(); }}>
      <Input ref={field} prefix={<SearchOutlined />} size="large" allowClear value={text} maxLength={160}
        placeholder="Task, Specialist, figure or file name" role="combobox" aria-label="Search project"
        aria-autocomplete="list" aria-controls="workspace-hits" aria-expanded={open}
        aria-activedescendant={hits.length ? 'workspace-hit-' + index : undefined}
        onChange={event => { setText(event.target.value); setActive(0); }}
        onKeyDown={event => {
          if (event.nativeEvent.isComposing || !hits.length) return;
          if (event.key === 'Enter') { event.preventDefault(); choose(hits[index]); }
          if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
          event.preventDefault();
          setActive((index + (event.key === 'ArrowDown' ? 1 : -1) + hits.length) % hits.length);
        }} />
      <div id="workspace-hits" role="listbox" ref={list} className="workspace-search-results" aria-label="Results">
        {hits.map((hit, position) => <div key={hit.kind + position} id={'workspace-hit-' + position}
          role="option" aria-selected={position === index} onClick={() => choose(hit)}>
          <span>{hit.kind}</span><div><strong>{hit.title}</strong><small title={hit.detail}>{hit.detail}</small></div>
        </div>)}
      </div>
      <small role="status">{request && !current ? 'Finding files…' : current?.failed
        ? 'File search unavailable. Try the Files panel.' : !request ? 'Type at least two characters to include files.'
        : (hits.length ? '↑ ↓ to select · Enter to open' : 'No matches.') + ' · Published results and nearby inputs. See Files for the full tree.'}
      </small>
    </Modal>
  </>;
}

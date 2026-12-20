import React, { useEffect, useRef, useState } from 'react';
import { Button, Drawer, Input, Switch, message, type InputRef } from 'antd';
import { AimOutlined, CompassOutlined, CopyOutlined, PlayCircleOutlined, QuestionCircleOutlined, SearchOutlined } from '@ant-design/icons';
import { lessons, type LessonId } from '../QuickTours/lessons';
import { copyText } from '../../utils/copyText';
import HoverHelp from './HoverHelp';
import { areas, findHelp, pageArea } from './catalog';
import { isVisible, savePreference, tipsEnabled, tipsKey } from './targets';
import './index.scss';

type Props = {
  page: string;
  onCanvas: boolean;
  lesson: LessonId;
  showTour: (id: LessonId) => void;
  touring: boolean;
};
const prompt = 'Check the available input files and describe what they contain. Flag missing information, then propose a first task with inputs and expected outputs. Wait for me to review the plan.';

function visibleTargets() {
  // Only when Help opens. Avoid scanning each card or file while moving the pointer.
  const map = new Map<string, Element>();
  document.querySelectorAll('[data-bio-help]').forEach(node => {
    const key = node.getAttribute('data-bio-help')!;
    if (!map.has(key) && isVisible(node)) map.set(key, node);
  });
  return map;
}

export default function ContextHelp({ page, onCanvas, lesson, showTour, touring }: Props) {
  const [enabled, setEnabled] = useState(tipsEnabled);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [targets, setTargets] = useState(new Map<string, Element>());
  const search = useRef<InputRef>(null);
  const afterClose = useRef<() => void>();
  const area = pageArea(page, onCanvas);
  const show = React.useCallback(() => {
    setQuery('');
    setTargets(visibleTargets());
    setOpen(true);
  }, []);
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (event.key !== '?' || event.isComposing || event.defaultPrevented || event.repeat ||
          event.metaKey || event.ctrlKey || event.altKey || open || touring) return;
      if (event.target instanceof Element && event.target.closest(
        'input,textarea,select,[contenteditable]:not([contenteditable=false]),[role=textbox],[role=combobox]')) return;
      if (Array.from(document.querySelectorAll('[role=dialog]')).some(isVisible)) return;
      event.preventDefault();
      show();
    };
    const storage = (event: StorageEvent) => { if (event.key === tipsKey) setEnabled(tipsEnabled()); };
    window.addEventListener('keydown', shortcut);
    window.addEventListener('storage', storage);
    return () => { window.removeEventListener('keydown', shortcut); window.removeEventListener('storage', storage); };
  }, [open, show, touring]);

  const closeThen = (callback?: () => void) => { afterClose.current = callback; setOpen(false); };
  const results = open ? findHelp(area, query) : [];
  const locate = (node: Element) => closeThen(() => {
    if (!isVisible(node)) { message.info('The control has moved. Reopen Help to find it again.'); return; }
    // Do not click the target or move focus into destructive actions.
    node.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
    node.setAttribute('data-bio-located', '');
    window.setTimeout(() => node.removeAttribute('data-bio-located'), 3600);
  });
  return <>
    <button className="bio-help-trigger" type="button" data-bio-help="nav.help"
      aria-label="Help" aria-haspopup="dialog" aria-expanded={open} aria-keyshortcuts="?" onClick={show}>
      <QuestionCircleOutlined />
    </button>
    <HoverHelp enabled={enabled} suspended={open || touring} />
    <Drawer title="Help" width="min(420px, 100vw)" rootClassName="bio-help-panel"
      open={open} onClose={() => closeThen()} afterOpenChange={visible => {
        if (visible) {
          if (window.matchMedia('(pointer: fine)').matches) search.current?.focus();
        } else {
          const action = afterClose.current;
          afterClose.current = undefined;
          setTargets(new Map());
          action?.();
        }
      }}>
      <div className="bio-help-search">
        <Input ref={search} prefix={<SearchOutlined />} value={query} allowClear
          onChange={event => setQuery(event.target.value)}
          aria-label="Search all help" placeholder="Search all help, e.g. Run or upload" />
        <div className="bio-help-toggle">
          <label htmlFor="bio-help-tips">Hover &amp; keyboard tips</label>
          <Switch id="bio-help-tips" aria-label="Hover and keyboard tips" checked={enabled}
            onChange={next => { setEnabled(next); savePreference(next); }} />
        </div>
        <p>{enabled ? 'Rest your pointer on a control or use Tab. Esc dismisses the tip.' : 'Automatic explanations are off. Search here or press ? for help anytime.'}</p>
      </div>
      <div className="bio-help-list" key={query.trim() ? 'search' : area}>
        {!query.trim() && <>
          <button type="button" className="bio-help-demo" onClick={() => closeThen(() => showTour(lesson))}>
            <PlayCircleOutlined /><span><small>Watch a quick tour</small>{lessons[lesson].title}</span>
          </button>
          {area === 'canvas' && <button type="button" className="bio-help-demo" data-bio-help="canvas.guide"
            onClick={() => closeThen(() => window.dispatchEvent(new Event('biogpt:workspace-guide')))}>
            <CompassOutlined /><span><small>Workspace guide</small>Find the next step for a task</span>
          </button>}
          {(area === 'canvas' || area === 'workspace') && <details className="bio-help-example">
            <summary>What should I ask my Specialist?</summary>
            <p>{prompt}</p>
            <Button icon={<CopyOutlined />} size="small" onClick={async () => {
              try { await copyText(prompt); message.success('Copied. Paste into Specialist Chat to review before sending.'); }
              catch { message.info('Select the example text to copy it manually.'); }
            }}>Copy example</Button>
          </details>}
        </>}
        <h3 aria-live="polite">{query.trim()
          ? results.length === 1 ? '1 matching tip' : results.length + ' matching tips'
          : 'On this page · ' + areas[area]}</h3>
        {!results.length && <p>Try a button name or a shorter phrase like “files”, “model” or “pause”.</p>}
        {results.map(item => <article key={item.key}>
          {query.trim() && <small>{areas[item.area]}</small>}
          <div className="bio-help-row">
            <strong>{item.title}</strong>
            {targets.has(item.key) && <button type="button" aria-label={'Locate: ' + item.title}
              onClick={() => locate(targets.get(item.key)!)}>
              <AimOutlined /> Locate
            </button>}
          </div>
          <p>{item.instruction}</p>
        </article>)}
      </div>
    </Drawer>
  </>;
}

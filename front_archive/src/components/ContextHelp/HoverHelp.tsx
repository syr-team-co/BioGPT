import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { BulbOutlined } from '@ant-design/icons';
import { areaOf, areas, tips } from './catalog';
import { helpPosition, isVisible, targetFor, type HelpTarget } from './targets';

type Hint = HelpTarget & { focus?: Element; compact?: boolean; point?: { x: number; y: number } };

function Bubble({ hint, dismiss }: { hint: Hint; dismiss: () => void }) {
  const id = useId();
  const tip = useRef<HTMLDivElement>(null);
  const { node, focus, point, key, compact } = hint;
  const [title, instruction] = tips[key];
  useLayoutEffect(() => {
    const panel = tip.current!;
    function reposition() {
      if (!isVisible(node) || targetFor(node)?.key !== key) return dismiss();
      const anchor = point ? { left: point.x, right: point.x, top: point.y, bottom: point.y } : node.getBoundingClientRect();
      const pos = helpPosition(anchor, panel.offsetWidth, panel.offsetHeight, window.innerWidth, window.innerHeight);
      panel.style.left = pos.left + 'px';
      panel.style.top = pos.top + 'px';
    }
    reposition();
    const observer = new ResizeObserver(reposition);
    observer.observe(node);
    observer.observe(panel);
    const refs = () => (focus?.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean);
    if (focus) focus.setAttribute('aria-describedby', [...refs(), id].join(' '));
    return () => {
      observer.disconnect();
      if (focus) {
        const remaining = refs().filter(x => x !== id);
        if (remaining.length) focus.setAttribute('aria-describedby', remaining.join(' '));
        else focus.removeAttribute('aria-describedby');
      }
    };
  }, [node, focus, point, key, id, dismiss]);
  return createPortal(<div id={id} ref={tip} role="tooltip" className={'bio-help-tip' + (compact ? ' is-compact' : '')}>
    {!compact && <div className="bio-help-section"><BulbOutlined /> {areas[areaOf(key)]}</div>}
    <strong>{compact ? node.getAttribute('aria-label') : title}</strong>
    {!compact && <div className="bio-help-instruction">{instruction}</div>}
  </div>, document.body);
}

// One delegated listener set also serves dynamic cards, menus and dialogs mounted in portals.
export default function HoverHelp({ enabled, suspended }: { enabled: boolean; suspended: boolean }) {
  const [hint, setHint] = useState<Hint>();
  const cancel = useRef<() => void>();
  const dismiss = React.useCallback(() => cancel.current?.(), []);
  useEffect(() => {
    if (suspended) return;
    let pending = 0;
    let leave = 0;
    let active: Hint | undefined;
    let keyboard = false;
    let pressed = false;
    function clear() {
      window.clearTimeout(pending);
      window.clearTimeout(leave);
      if (active) setHint(undefined);
      active = undefined;
    }
    cancel.current = clear;
    function schedule(candidate: Hint | undefined) {
      if (candidate && active?.node === candidate.node && active.key === candidate.key && active.focus === candidate.focus) {
        window.clearTimeout(leave);
        return;
      }
      clear();
      if (!candidate) return;
      const { node, focus } = candidate;
      if (!enabled) {
        if (!node.matches('button[aria-label]') || node.textContent?.trim()) return;
        candidate.compact = true;
      }
      active = candidate;
      pending = window.setTimeout(() => {
        if (!isVisible(node) || (focus ? document.activeElement !== focus : !node.matches(':hover'))) return clear();
        if (node.closest('.ant-select-open, [aria-expanded=true]') || node.querySelector('[aria-expanded=true]')) return clear();
        if (!focus && node.contains(document.activeElement) && document.activeElement?.matches('input,textarea,[contenteditable]')) return clear();
        setHint(candidate);
      }, focus ? 230 : 550);
    }
    function over(event: PointerEvent) {
      if (event.pointerType === 'touch' || pressed || event.buttons) return;
      const target = targetFor(event.target);
      if (!target) {
        if (active && event.target instanceof Element && event.target.closest('button,a,input,textarea,select,[role=button]')) clear();
        return;
      }
      schedule(target.key === 'canvas.connection' ? { ...target, point: { x: event.clientX, y: event.clientY } } : target);
    }
    function out(event: PointerEvent) {
      if (!active || active.focus) return;
      if (event.relatedTarget instanceof Node && active.node.contains(event.relatedTarget)) return;
      window.clearTimeout(leave);
      leave = window.setTimeout(clear, 150);
    }
    function focusIn(event: FocusEvent) {
      const hit = keyboard && targetFor(event.target);
      if (hit && event.target instanceof Element) schedule({ ...hit, focus: event.target });
    }
    function focusOut() { if (active?.focus) clear(); }
    function keyDown(event: KeyboardEvent) {
      keyboard = true;
      if (!event.isComposing && !['Shift', 'Control', 'Meta', 'Alt'].includes(event.key)) clear();
    }
    function down() { pressed = true; keyboard = false; clear(); }
    function release() { pressed = false; }
    function blur() { release(); clear(); }
    const controller = new AbortController();
    const options = { capture: true, passive: true, signal: controller.signal };
    document.addEventListener('pointerover', over, options);
    document.addEventListener('pointerout', out, options);
    document.addEventListener('pointerdown', down, options);
    document.addEventListener('pointerup', release, options);
    document.addEventListener('pointercancel', release, options);
    document.addEventListener('focusin', focusIn, options);
    document.addEventListener('focusout', focusOut, options);
    document.addEventListener('keydown', keyDown, options);
    document.addEventListener('scroll', clear, options);
    document.addEventListener('visibilitychange', blur, options);
    window.addEventListener('blur', blur, options);
    window.addEventListener('resize', clear, options);
    return () => { controller.abort(); clear(); cancel.current = undefined; };
  }, [enabled, suspended]);
  return hint && !suspended ? <Bubble hint={hint} dismiss={dismiss} /> : null;
}

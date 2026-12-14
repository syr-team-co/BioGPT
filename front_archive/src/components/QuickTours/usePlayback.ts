import { useEffect, useState } from 'react';
import { duration, stepAt, type LessonId } from './lessons';

export function usePlayback(id: LessonId, loop = false) {
  const length = duration(id);
  const [position, setPosition] = useState(0);
  const [requested, requestPlay] = useState(() => !window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const [hidden, setHidden] = useState(document.hidden);
  const ended = position >= length;
  const playing = requested && !hidden && !ended;

  useEffect(() => {
    const onVisibility = () => setHidden(document.hidden);
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    const onChange = () => { if (motion.matches) requestPlay(false); };
    document.addEventListener('visibilitychange', onVisibility);
    motion.addEventListener('change', onChange);
    return () => {
      document.removeEventListener('visibilitychange', onVisibility);
      motion.removeEventListener('change', onChange);
    };
  }, []);

  useEffect(() => {
    if (!playing) return;
    let last = performance.now();
    const timer = window.setInterval(() => {
      const now = performance.now();
      const delta = now - last;
      last = now;
      setPosition(prev => loop ? (prev + delta) % length : Math.min(length, prev + delta));
    }, 100);
    return () => window.clearInterval(timer);
  }, [playing, loop, length]);

  const toggle = () => {
    if (ended) setPosition(0);
    requestPlay(!playing);
  };
  const seek = (ms: number) => {
    if (ended) requestPlay(false);
    setPosition(Math.max(0, Math.min(ms, length)));
  };
  return { position, step: stepAt(id, position), length, playing, ended, toggle, seek };
}

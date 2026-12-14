import React, { useEffect, useState } from 'react';
import { Modal } from 'antd';
import {
  ArrowRightOutlined, CheckCircleFilled, LeftOutlined, PauseOutlined, PlayCircleFilled,
  CaretRightFilled, RedoOutlined, RightOutlined,
} from '@ant-design/icons';
import { useNavigate } from 'react-router';
import { duration, lessonIds, lessons, stepMs, type LessonId } from './lessons';
import { usePlayback } from './usePlayback';
import LessonDrawing from './LessonScene';
import './index.scss';

const clock = (ms: number) => `0:${String(Math.floor(ms / 1000)).padStart(2, '0')}`;

const LessonScene = React.memo(LessonDrawing);
function Scene({ id, playback }: { id: LessonId; playback: ReturnType<typeof usePlayback> }) {
  const { step, position, playing } = playback;
  const stage = React.useRef<HTMLSpanElement>(null);
  // Let the browser interpolate motion between caption ticks. Only resync on
  // seeks, paused frames and transitions; the browser also honors reduced motion.
  React.useLayoutEffect(() => {
    const offset = position - step * stepMs;
    for (const animation of stage.current?.getAnimations({ subtree: true }) ?? []) {
      if (!playing) {
        // Apply the hold time after pause(), which otherwise takes effect on the next frame.
        animation.pause();
        animation.currentTime = offset;
      } else {
        if (Math.abs(Number(animation.currentTime) - offset) > 100) animation.currentTime = offset;
        if (animation.playState !== 'running') animation.play();
      }
    }
  }, [position, step, playing]);
  return <span className="tour-stage" ref={stage}>
    <LessonScene key={step} lesson={id} step={step} />
  </span>;
}

function Preview({ id, watch }: { id: LessonId; watch: () => void }) {
  const playback = usePlayback(id, true);
  return <button type="button" className="tour-preview" aria-haspopup="dialog" onClick={watch}>
    <Scene id={id} playback={playback} />
    <strong>{lessons[id].title}</strong>
    <span><PlayCircleFilled /> Watch quick tour · {clock(duration(id))}</span>
  </button>;
}

function Player({ id, onComplete }: { id: LessonId; onComplete: (id: LessonId) => void }) {
  const playback = usePlayback(id);
  const { position, length, step, playing, ended, toggle, seek } = playback;
  const steps = lessons[id].steps;
  const caption = steps[step];
  const label = ended ? 'Replay' : playing ? 'Pause' : 'Play';
  useEffect(() => {
    if (ended) onComplete(id);
  }, [ended, id, onComplete]);

  return <div className="tour-player">
    <Scene id={id} playback={playback} />
    <div className="tour-controls">
      <button type="button" className="tour-play" title={label} aria-label={label} onClick={toggle}>
        {ended ? <RedoOutlined /> : playing ? <PauseOutlined /> : <CaretRightFilled />}
      </button>
      <button type="button" title="Previous step" aria-label="Previous step" disabled={step === 0}
        onClick={() => seek((step - 1) * stepMs)}><LeftOutlined /></button>
      <button type="button" title="Next step" aria-label="Next step" disabled={step === steps.length - 1}
        onClick={() => seek((step + 1) * stepMs)}><RightOutlined /></button>
      <input type="range" aria-label="Tour position" aria-valuetext={clock(position)}
        min={0} max={length} step={100} value={Math.round(position / 100) * 100}
        onChange={event => seek(Number(event.target.value))} />
      <span>{clock(position)} / {clock(length)}</span>
    </div>
    <div className="tour-caption" aria-live="polite" aria-atomic="true">
      <div className="tour-step-index">{step + 1} / {steps.length}</div>
      <strong>{caption.title}</strong>
      <p>{caption.caption}</p>
    </div>
  </div>;
}

const watchedKey = 'biogpt.quick-tours.v1';
function watchedLessons(): LessonId[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(watchedKey) || '[]');
    return Array.isArray(value) ? lessonIds.filter(id => value.includes(id)) : [];
  } catch { return []; }
}

interface Props {
  initial: LessonId;
  current: string;
  preview?: () => void;
  onClose: () => void;
}

function Library({ initial, current, onClose }: Props) {
  const [selected, setSelected] = useState(initial);
  const [watched, setWatched] = useState(watchedLessons);
  const navigate = useNavigate();
  const lesson = lessons[selected];
  const order = [initial, ...lessonIds.filter(id => id !== initial).sort((a, b) =>
    Number(lessons[b].destination === current) - Number(lessons[a].destination === current))];
  useEffect(() => {
    // Advancing to the last frame disables the focused Next button. Escape
    // should still close this dialog if the browser moved focus to the body.
    const dismiss = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.isComposing) return;
      e.stopPropagation();
      onClose();
    };
    document.addEventListener('keydown', dismiss, true);
    return () => document.removeEventListener('keydown', dismiss, true);
  }, [onClose]);
  const complete = React.useCallback((id: LessonId) => {
    setWatched(previous => previous.includes(id) ? previous : [...previous, id]);
  }, []);
  useEffect(() => {
    if (!watched.length) return;
    try { localStorage.setItem(watchedKey, JSON.stringify(watched)); } catch { /* Storage is optional. */ }
  }, [watched]);

  const navigateToLesson = () => {
    onClose();
    if (current !== lesson.destination) navigate(lesson.destination);
  };

  return <Modal open title="Quick tours" footer={null} width={1020} className="tour-modal"
    onCancel={onClose} maskClosable={false}>
    <div className="tour-content">
      <nav aria-label="Choose a tour">
        {order.map((id, index) => (
          <button key={id} type="button" onClick={() => setSelected(id)}
            aria-current={selected === id ? 'step' : undefined}>
            <span className="tour-number">{watched.includes(id)
              ? <CheckCircleFilled aria-label="Watched" /> : String(index + 1).padStart(2, '0')}</span>
            <span>{lessons[id].title}</span>
            <small>{clock(duration(id))}</small>
          </button>
        ))}
      </nav>
      <section aria-label={lesson.title}>
        <Player key={selected} id={selected} onComplete={complete} />
        <div className="tour-footer">
          <span>Demo only · No files or tasks are changed.</span>
          <button type="button" onClick={navigateToLesson}>
            {current === lesson.destination ? 'Back to' : 'Open'} {lesson.page} <ArrowRightOutlined />
          </button>
        </div>
      </section>
    </div>
  </Modal>;
}

export default function QuickTours(props: Props) {
  return props.preview ? <Preview key={props.initial} id={props.initial} watch={props.preview} /> : <Library {...props} />;
}

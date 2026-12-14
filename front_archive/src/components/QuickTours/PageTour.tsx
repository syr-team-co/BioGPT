import React, { createContext, useContext, useState } from 'react';
import { Button, Popover } from 'antd';
import { PlayCircleOutlined } from '@ant-design/icons';
import { duration, lessons, type LessonId } from './lessons';

export const OpenTour = createContext<((id: LessonId) => void) | null>(null);
const QuickTours = React.lazy(() => import('./index'));

export default function PageTour({ id }: { id: LessonId }) {
  const open = useContext(OpenTour);
  const [preview, setPreview] = useState(false);
  if (!open) return null;
  const close = () => setPreview(false);
  const watch = () => { close(); open(id); };
  return <Popover placement="bottomRight" trigger="hover" mouseEnterDelay={0.55}
    open={preview} onOpenChange={setPreview} classNames={{ root: 'tour-inline-popup' }}
    content={<React.Suspense fallback={<span>Loading tour…</span>}>
      {preview && <QuickTours initial={id} current={lessons[id].destination} preview={watch} onClose={close} />}
    </React.Suspense>}>
    <Button className="page-tour" type="link" icon={<PlayCircleOutlined />}
      aria-label={'Watch: ' + lessons[id].title} aria-haspopup="dialog" onClick={watch}
      onKeyDown={event => { if (event.key === 'Escape') close(); }}>
      {lessons[id].title} · {duration(id) / 1000}s
    </Button>
  </Popover>;
}

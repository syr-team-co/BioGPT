import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Image, Space } from 'antd';
import { FullscreenOutlined, MinusOutlined, PlusOutlined } from '@ant-design/icons';

type Size = { width: number; height: number };
export type ImageFit = 'width' | 'page' | 'zoom';

export function imagePreviewScale(mode: ImageFit, natural: Size, viewport: Size, zoom: number): number {
  if (!natural.width || !natural.height || !viewport.width || !viewport.height) return 1;
  if (mode === 'zoom') return Math.min(8, Math.max(0.01, zoom));
  const widthScale = Math.max(1, viewport.width - 32) / natural.width;
  return mode === 'width' ? widthScale : Math.min(widthScale, Math.max(1, viewport.height - 32) / natural.height);
}

export default function ArtifactImagePreview({ src, alt, active = true }: {
  src: string; alt: string; active?: boolean;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const [viewport, setViewport] = useState<Size>({ width: 0, height: 0 });
  const [natural, setNatural] = useState<Size>({ width: 0, height: 0 });
  const [mode, setMode] = useState<ImageFit>('width');
  const [zoom, setZoom] = useState(1);
  const [fullscreen, setFullscreen] = useState(false);
  const [imageError, setImageError] = useState(false);
  const [imageAttempt, setImageAttempt] = useState(0);
  const scale = imagePreviewScale(mode, natural, viewport, zoom);

  useEffect(() => {
    if (!active) setFullscreen(false);
    const element = viewportRef.current;
    if (!active || !element) return;
    const measure = () => setViewport({ width: element.clientWidth, height: element.clientHeight });
    measure();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure);
      return () => window.removeEventListener('resize', measure);
    }
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [active]);

  const changeZoom = (next: number) => {
    setZoom(Math.min(8, Math.max(0.01, next)));
    setMode('zoom');
  };

  return <section aria-label="Figure viewer">
    {imageError && <Alert type="error" showIcon message="The image could not be downloaded."
      description="Retry the original image; your file has not been changed."
      action={<Button size="small" onClick={() => {setImageError(false); setImageAttempt(value => value + 1);}}>Retry image</Button>}
      style={{marginBottom:8}} />}
    <Space wrap size={6} style={{ marginBottom: 8 }}>
      <Button size="small" type={mode === 'width' ? 'primary' : 'default'} onClick={() => setMode('width')}>Fit width</Button>
      <Button size="small" type={mode === 'page' ? 'primary' : 'default'} onClick={() => setMode('page')}>Fit page</Button>
      <Button size="small" onClick={() => changeZoom(1)}>100% / Original size</Button>
      <Button size="small" aria-label="Zoom out" icon={<MinusOutlined />} disabled={scale <= 0.01}
        onClick={() => changeZoom(scale / 1.25)} />
      <span role="status" aria-label="Image zoom" style={{ minWidth: 44, textAlign: 'center', fontVariantNumeric: 'tabular-nums' }}>
        {Math.round(scale * 100)}%
      </span>
      <Button size="small" aria-label="Zoom in" icon={<PlusOutlined />} disabled={scale >= 8}
        onClick={() => changeZoom(scale * 1.25)} />
      <Button size="small" icon={<FullscreenOutlined />} onClick={() => setFullscreen(true)}>Fullscreen image</Button>
      {!!natural.width && <span style={{ color: '#64748b', fontSize: 12 }}>{natural.width} × {natural.height} px</span>}
    </Space>
    <div ref={viewportRef} data-testid="artifact-image-viewport" tabIndex={0}
      aria-label="Scrollable figure preview" style={{ height: 'calc(100dvh - 185px)', minHeight: 220,
        overflow: 'auto', padding: 16, boxSizing: 'border-box', background: '#f1f5f9',
        border: '1px solid #e2e8f0', borderRadius: 8 }}>
      <Image key={`${src}:${imageAttempt}`} src={src} alt={alt} title="Click for fullscreen; scroll to zoom and drag to pan there"
        onError={() => setImageError(true)}
        width={natural.width ? Math.max(1, Math.round(natural.width * scale)) : '100%'}
        style={{ display: 'block', maxWidth: 'none', maxHeight: 'none', background: '#fff' }}
        wrapperStyle={{ display: 'block', margin: '0 auto' }}
        onLoadCapture={event => {
          // rc-image puts event props on its wrapper, not on the img itself.
          const image = event.target as HTMLImageElement;
          if (image.naturalWidth && image.naturalHeight) {
            setImageError(false);
            setNatural({ width: image.naturalWidth, height: image.naturalHeight });
          }
        }}
        preview={{ visible: fullscreen, onVisibleChange: setFullscreen, movable: true,
          maskClosable: false,
          scaleStep: 0.25, minScale: 0.1, maxScale: 50,
          mask: false }} />
    </div>
  </section>;
}

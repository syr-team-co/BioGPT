import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  EyeOutlined,
  DragOutlined,
  FullscreenExitOutlined,
  FullscreenOutlined,
  ReloadOutlined,
  SearchOutlined,
  ZoomInOutlined,
  ZoomOutOutlined,
} from '@ant-design/icons';
import { Button, Segmented, Space, Tooltip, Typography } from 'antd';
import './index.scss';

interface ImageResultProps {
  src: string;
  alt?: string;
  title?: string;
}

type ViewMode = 'scroll' | 'zoom';
type FitMode = 'page' | 'width' | 'height' | 'actual';

const getLowerPathname = (url: string): string => {
  const raw = String(url || '');
  const noHash = raw.split('#')[0] || '';
  const noQuery = noHash.split('?')[0] || '';
  return noQuery.toLowerCase();
};

const getDisplayName = (rawUrl: string, fallback?: string): string => {
  const clean = String(rawUrl || '')
    .split('#')[0]
    .split('?')[0]
    .replace(/\\/g, '/');
  const base = clean.split('/').filter(Boolean).pop() || '';
  return String(fallback || '').trim() || base || 'Generated Result';
};

const ImageResult: React.FC<ImageResultProps> = ({ src, alt, title }) => {
  const isPdf = getLowerPathname(src).endsWith('.pdf');
  const displayName = useMemo(() => getDisplayName(src, title || alt), [src, title, alt]);
  const pdfSrc = useMemo(() => {
    if (!isPdf || !src) return src;
    const connector = src.includes('?') ? '&' : '?';
    return `${src}${connector}t=${Date.now()}`;
  }, [src, isPdf]);

  const wrapperRef = useRef<HTMLDivElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const isDragging = useRef(false);
  const startPos = useRef({ x: 0, y: 0, scrollLeft: 0, scrollTop: 0 });
  const modeRef = useRef<ViewMode>('scroll');
  const scaleRef = useRef(1);

  const [mode, setMode] = useState<ViewMode>('scroll');
  const [fitMode, setFitMode] = useState<FitMode>('page');
  const [scale, setScale] = useState(1);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [loadError, setLoadError] = useState(false);

  const isZoomed = scale !== 1;
  const allowScroll = isZoomed || fitMode !== 'page';
  const zoomPercent = Math.round(scale * 100);

  const applyScale = useCallback((nextScale: number) => {
    const normalized = Math.min(Math.max(nextScale, 0.1), 20.0);
    setScale(normalized);
    scaleRef.current = normalized;
  }, []);

  const handleFitModeChange = (value: string | number) => {
    const next = value as FitMode;
    setFitMode(next);
  };

  useEffect(() => {
    modeRef.current = mode;
  }, [mode]);

  useEffect(() => {
    scaleRef.current = scale;
  }, [scale]);

  useEffect(() => {
    const onFullscreenChange = () => {
      setIsFullscreen(Boolean(document.fullscreenElement));
    };
    document.addEventListener('fullscreenchange', onFullscreenChange);
    return () => document.removeEventListener('fullscreenchange', onFullscreenChange);
  }, []);

  useEffect(() => {
    applyScale(1);
    setLoadError(false);
    if (containerRef.current) {
      containerRef.current.scrollLeft = 0;
      containerRef.current.scrollTop = 0;
    }
  }, [applyScale, src]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const onWheel = (e: WheelEvent) => {
      if (modeRef.current !== 'zoom') return;
      e.preventDefault();
      e.stopPropagation();

      const rect = container.getBoundingClientRect();
      const mouseX = e.clientX - rect.left;
      const mouseY = e.clientY - rect.top;

      const currentScale = scaleRef.current;
      const zoomFactor = e.deltaY < 0 ? 1.1 : 0.9;
      const newScale = Math.min(Math.max(0.1, currentScale * zoomFactor), 20.0);
      if (newScale === currentScale) return;

      const { scrollLeft, scrollTop } = container;
      const ratio = newScale / currentScale;
      container.scrollLeft = (scrollLeft + mouseX) * ratio - mouseX;
      container.scrollTop = (scrollTop + mouseY) * ratio - mouseY;

      applyScale(newScale);
    };

    container.addEventListener('wheel', onWheel, { passive: false });
    return () => container.removeEventListener('wheel', onWheel);
  }, []);

  const handleMouseDown = (e: React.MouseEvent) => {
    if (modeRef.current !== 'scroll') return;
    e.preventDefault();
    isDragging.current = true;
    const container = containerRef.current;
    if (!container) return;
    startPos.current = {
      x: e.clientX,
      y: e.clientY,
      scrollLeft: container.scrollLeft,
      scrollTop: container.scrollTop,
    };
    container.style.cursor = 'grabbing';
  };

  const handleMouseMove = (e: React.MouseEvent) => {
    if (!isDragging.current || !containerRef.current) return;
    e.preventDefault();
    const dx = e.clientX - startPos.current.x;
    const dy = e.clientY - startPos.current.y;
    containerRef.current.scrollLeft = startPos.current.scrollLeft - dx;
    containerRef.current.scrollTop = startPos.current.scrollTop - dy;
  };

  const handleMouseUp = () => {
    isDragging.current = false;
    if (containerRef.current) {
      containerRef.current.style.cursor = modeRef.current === 'zoom' ? 'zoom-in' : 'grab';
    }
  };

  const handleReset = useCallback(() => {
    applyScale(1);
    setFitMode('page');
    if (containerRef.current) {
      containerRef.current.scrollLeft = 0;
      containerRef.current.scrollTop = 0;
    }
  }, [applyScale]);

  const toggleFullscreen = useCallback(async () => {
    const node = wrapperRef.current;
    if (!node) return;
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      } else {
        await node.requestFullscreen();
      }
    } catch (_err) {
      // Best-effort only.
    }
  }, []);

  useEffect(() => {
    const node = wrapperRef.current;
    if (!node || isPdf) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      if (e.key === '+' || e.key === '=') {
        e.preventDefault();
        if (modeRef.current === 'zoom') applyScale(scaleRef.current * 1.2);
      } else if (e.key === '-') {
        e.preventDefault();
        if (modeRef.current === 'zoom') applyScale(scaleRef.current * 0.8);
      } else if (e.key === '0') {
        e.preventDefault();
        handleReset();
      } else if (e.key.toLowerCase() === 'f') {
        e.preventDefault();
        toggleFullscreen();
      }
    };
    node.addEventListener('keydown', onKeyDown);
    return () => node.removeEventListener('keydown', onKeyDown);
  }, [applyScale, handleReset, isPdf, toggleFullscreen]);

  if (isPdf) {
    return (
      <div ref={wrapperRef} className="image-result-wrapper pdf-viewer-shell" tabIndex={0} aria-label={displayName}>
        <div className="image-viewer-toolbar">
          <div className="image-viewer-controls image-viewer-controls--minimal">
            <Tooltip title={isFullscreen ? 'Exit Fullscreen' : 'Fullscreen'}>
              <Button
                size="small"
                icon={isFullscreen ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
                onClick={toggleFullscreen}
              />
            </Tooltip>
          </div>
        </div>
        <div className="pdf-frame-shell">
          <iframe src={pdfSrc} title={displayName || 'PDF Result'} style={{ width: '100%', height: '100%', border: 'none' }} />
        </div>
      </div>
    );
  }

  const imageContentClassName = `image-content image-content--${isZoomed ? 'zoom' : fitMode}`;
  const imageContentStyle: React.CSSProperties = isZoomed
    ? { width: `${scale * 100}%`, height: `${scale * 100}%` }
    : {};

  const imageStyle: React.CSSProperties = isZoomed
    ? { width: '100%', height: '100%', maxWidth: 'none', maxHeight: 'none' }
    : {};

  return (
    <div
      ref={wrapperRef}
      className="image-result-wrapper"
      tabIndex={0}
      onMouseLeave={handleMouseUp}
      onMouseUp={handleMouseUp}
      aria-label={displayName}
    >
      <div className="image-viewer-toolbar">
        <div className="image-viewer-controls image-viewer-controls--minimal">
          <Segmented
            className="image-viewer-segmented"
            size="small"
            value={mode}
            onChange={(value) => {
              setMode(value as ViewMode);
              modeRef.current = value as ViewMode;
            }}
            options={[
              {
                label: (
                  <Space size={4}>
                    <DragOutlined />
                    <span>Scroll</span>
                  </Space>
                ),
                value: 'scroll',
              },
              {
                label: (
                  <Space size={4}>
                    <SearchOutlined />
                    <span>Zoom</span>
                  </Space>
                ),
                value: 'zoom',
              },
            ]}
          />

          <Segmented
            className="image-viewer-segmented"
            size="small"
            value={fitMode}
            onChange={handleFitModeChange}
            options={[
              { label: 'Fit', value: 'page' },
              { label: 'W', value: 'width' },
              { label: 'H', value: 'height' },
              { label: '100%', value: 'actual' },
            ]}
          />

          <div className="image-viewer-zoom-chip">{zoomPercent}%</div>
          <Tooltip title="Zoom Out">
            <Button
              size="small"
              icon={<ZoomOutOutlined />}
              disabled={mode !== 'zoom' || scale <= 0.11}
              onClick={() => {
                applyScale(scale * 0.8);
              }}
            />
          </Tooltip>
          <Tooltip title="Zoom In">
            <Button
              size="small"
              icon={<ZoomInOutlined />}
              disabled={mode !== 'zoom' || scale >= 19.99}
              onClick={() => {
                applyScale(scale * 1.2);
              }}
            />
          </Tooltip>
          <Tooltip title="Reset View">
            <Button size="small" icon={<ReloadOutlined />} onClick={handleReset} />
          </Tooltip>
          <Tooltip title={isFullscreen ? 'Exit Fullscreen' : 'Fullscreen'}>
            <Button
              size="small"
              icon={isFullscreen ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
              onClick={toggleFullscreen}
            />
          </Tooltip>
        </div>
      </div>

      <div
        className={`image-scroll-container ${mode === 'zoom' ? 'cursor-zoom' : 'cursor-grab'}`}
        ref={containerRef}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onDoubleClick={() => {
          if (mode === 'zoom') {
            handleReset();
          } else {
            setFitMode(fitMode === 'actual' ? 'page' : 'actual');
          }
        }}
        style={{
          display: 'flex',
          justifyContent: 'center',
          alignItems: 'center',
          height: '100%',
          width: '100%',
          overflow: allowScroll ? 'auto' : 'hidden',
        }}
      >
        <div className={imageContentClassName} style={imageContentStyle}>
          {!loadError ? (
            <img
              src={src}
              alt={alt || 'Result'}
              draggable={false}
              style={imageStyle}
              onLoad={() => {
                setLoadError(false);
              }}
              onError={() => {
                setLoadError(true);
              }}
            />
          ) : (
            <div className="image-viewer-empty">
              <EyeOutlined />
              <Typography.Text strong>Preview unavailable</Typography.Text>
              <Typography.Text type="secondary">
                The image could not be rendered in the embedded viewer. Use the parent panel to open or download the file directly.
              </Typography.Text>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

export default ImageResult;

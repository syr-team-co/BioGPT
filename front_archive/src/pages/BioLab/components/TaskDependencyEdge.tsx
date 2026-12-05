import React, { useEffect, useRef, useState } from 'react';
import { BaseEdge, getSmoothStepPath, useStore, type EdgeProps } from 'reactflow';
import { TASK_LINK_COLORS, taskLinkDirection, taskLinkMotion, taskLinkOpacity, type TaskLinkDirection } from '../TaskDependencyFocus';

type NavigationData = { direction?: TaskLinkDirection; focusedTaskId?: string };
type PathSample = { x: number; y: number; angle: number };

/** Fixed signs follow the routed path; only their opacity pulses source → target. */
export default function TaskDependencyEdge(props: EdgeProps<NavigationData>) {
  const [path, labelX, labelY] = getSmoothStepPath(props);
  const direction = taskLinkDirection(props, props.data?.focusedTaskId);
  const showNavigation = !!direction && direction === props.data?.direction;
  const zoom = useStore(state => state.transform[2]);
  const measureRef = useRef<SVGPathElement>(null);
  const pulseRef = useRef<SVGGElement>(null);
  const [measurement, setMeasurement] = useState<{ path: string; zoom: number; length: number;
    positions: PathSample[] }>();
  useEffect(() => {
    if (!showNavigation) return;
    const geometry = measureRef.current;
    const length = geometry?.getTotalLength();
    if (!geometry || !length || !Number.isFinite(length)) return;
    const count = taskLinkMotion(length, zoom).count;
    const positions = Array.from({ length: count }, (_, index) => {
      const distance = (index + 0.5) * length / count;
      const point = geometry.getPointAtLength(distance);
      const before = geometry.getPointAtLength(Math.max(0, distance - 1));
      const after = geometry.getPointAtLength(Math.min(length, distance + 1));
      return { x: point.x, y: point.y, angle: Math.atan2(after.y - before.y, after.x - before.x) * 180 / Math.PI };
    });
    setMeasurement({ path, zoom, length, positions });
  }, [path, zoom, showNavigation]);

  const measured = measurement?.path === path && measurement.zoom === zoom ? measurement : undefined;
  const motion = taskLinkMotion(measured?.length || 1, zoom);
  useEffect(() => {
    if (!showNavigation || !measured || !pulseRef.current) return;
    const signs = Array.from(pulseRef.current.children) as SVGGElement[];
    const started = performance.now();
    let frameId = 0;
    let previousFrame = -Infinity;
    const paint = (now: number) => {
      // Paint at 30 fps without React renders, SVG SMIL or CSS animation preferences.
      // Opacity only: no spatial motion or rapid flashing; the wave is explicitly selected.
      if (now - previousFrame >= 1000 / 30) {
        const elapsed = (now - started) / 1000;
        signs.forEach((sign, index) => {
          sign.style.opacity = taskLinkOpacity(elapsed, index, motion).toFixed(3);
        });
        previousFrame = now;
      }
      frameId = requestAnimationFrame(paint);
    };
    frameId = requestAnimationFrame(paint);
    return () => cancelAnimationFrame(frameId);
  }, [showNavigation, measured, motion.pulseDuration, motion.pulseDelay]);

  // A stale custom edge must never draw arrows for an unrelated task.
  if (!showNavigation || !direction) return <BaseEdge id={props.id} path={path} labelX={labelX} labelY={labelY}
    label={props.label} labelStyle={props.labelStyle} labelBgStyle={props.labelBgStyle}
    interactionWidth={props.interactionWidth} markerEnd={props.markerEnd} style={props.style} />;

  const color = TASK_LINK_COLORS[direction];
  return <>
    <path ref={measureRef} d={path} fill="none" stroke="none" pointerEvents="none" aria-hidden="true" />
    <BaseEdge id={props.id} path={path} labelX={labelX} labelY={labelY}
      label={props.label} labelStyle={props.labelStyle} labelBgStyle={props.labelBgStyle}
      interactionWidth={props.interactionWidth}
      style={{ ...props.style, stroke: color, strokeWidth: 0.65, strokeDasharray: undefined,
        vectorEffect: 'non-scaling-stroke', opacity: 0.25 }} />
    <g ref={pulseRef} className="task-dependency-motion" aria-hidden="true" pointerEvents="none" fill="none"
      data-direction={direction} data-focused-task={props.data?.focusedTaskId}
      data-motion="opacity-wave" data-animation-driver="frames"
      opacity={0.9} stroke={color} strokeWidth={0.7} strokeLinecap="round" strokeLinejoin="round">
      {measured?.positions.map((position, index) => <g key={index} className="task-dependency-pulse"
        transform={`translate(${position.x} ${position.y}) rotate(${position.angle})`}
        opacity={0.06}>
        <g className="task-dependency-chevron" transform={`scale(${motion.scale})`}>
          <path d="M -0.8 -1.6 L 0.5 0 L -0.8 1.6" />
        </g>
      </g>)}
    </g>
  </>;
}

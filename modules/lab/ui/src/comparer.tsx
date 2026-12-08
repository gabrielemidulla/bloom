/**
 * The Image Comparer: two pictures one over the other, the first left of
 * a slider that follows the pointer and the second right of it, as
 * rgthree's "Slide" mode does.
 */

import {type PointerEvent, useRef, useState} from 'react';

import type {ImageOutput} from './api';
import {across} from './made';
import {Picture} from './picture';

// How far a finger moves before a touch is a drag rather than a tap.
const TAP = 6;

/**
 * Both pictures in a frame of the first's proportions, each as large as
 * fits in its own, centred. A pointer over it moves the slider without a press; a
 * finger drags it; the keyboard moves it as a slider. A click or tap
 * opens the picture on that side of the slider.
 */
export function Comparer({
  node,
  a,
  b,
  onOpen,
}: {
  node: string;
  a: ImageOutput;
  b: ImageOutput;
  onOpen: (picture: string) => void;
}) {
  const [at, setAt] = useState(50);
  const touch = useRef<{x: number; moved: boolean} | null>(null);
  const follow = (event: PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    setAt(across(event.clientX, box.left, box.width));
  };
  const shown = Math.round(at);
  return (
    <div className="relative">
      <input
        type="range"
        min={0}
        max={100}
        step={1}
        value={shown}
        aria-label={`Compare the pictures of “${node}”`}
        aria-valuetext={`Image a to ${shown}%, image b from there`}
        className="peer nodrag sr-only"
        onChange={event => setAt(Number(event.target.value))}
      />
      <div
        style={{aspectRatio: a.width / a.height}}
        className="nodrag nopan nowheel relative max-h-64 w-full cursor-ew-resize touch-none overflow-hidden rounded-(--radius-item) bg-muted select-none peer-focus-visible:ring-[3px] peer-focus-visible:ring-ring/50"
        onPointerMove={event => {
          if (event.pointerType === 'touch') {
            const started = touch.current;
            if (!started) return;
            started.moved ||= Math.abs(event.clientX - started.x) > TAP;
          }
          follow(event);
        }}
        onPointerDown={event => {
          if (event.pointerType !== 'touch') return;
          event.currentTarget.setPointerCapture(event.pointerId);
          touch.current = {x: event.clientX, moved: false};
        }}
        onPointerUp={event => {
          const dragged = touch.current?.moved;
          touch.current = null;
          if (dragged) return;
          const box = event.currentTarget.getBoundingClientRect();
          const left = across(event.clientX, box.left, box.width) < at;
          onOpen((left ? a : b).id);
        }}
        onPointerCancel={() => {
          touch.current = null;
        }}
      >
        <Picture
          id={b.id}
          alt=""
          quiet
          className="absolute inset-0 size-full"
        />
        <div
          className="absolute inset-0"
          style={{clipPath: `inset(0 ${100 - at}% 0 0)`}}
        >
          <Picture
            id={a.id}
            alt=""
            quiet
            className="absolute inset-0 size-full"
          />
        </div>
        <div
          aria-hidden
          style={{left: `${at}%`}}
          className="pointer-events-none absolute inset-y-0 w-0.5 -translate-x-1/2 bg-background shadow-(--shadow-raised)"
        />
        <span
          aria-hidden
          className="pointer-events-none absolute top-2 left-2 rounded-full bg-background/80 px-2 text-caption"
        >
          Image a
        </span>
        <span
          aria-hidden
          className="pointer-events-none absolute top-2 right-2 rounded-full bg-background/80 px-2 text-caption"
        >
          Image b
        </span>
      </div>
    </div>
  );
}

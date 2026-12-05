/**
 * Simple and Advanced: what a person chose to see. Simple shows outcomes;
 * Advanced adds what names or tunes the machinery (a model, a parameter, an
 * id, a raw payload, a measurement). It never changes what they may do: a
 * control inside `<Advanced>` still checks its permission, and so does the
 * endpoint behind it.
 *
 * This file and the bridge are the only readers of the mode (a lint rule,
 * `@bloom/ui/eslint`, keeps it so). The dashboard feeds `ModeProvider` from
 * the signed-in person; `BloomProvider` feeds it from the bridge.
 */

import {createContext, useContext, useEffect, useState} from 'react';
import {flushSync} from 'react-dom';

import type {Mode} from './bridge/protocol';

export type {Mode} from './bridge/protocol';

const AdvancedContext = createContext(false);

/**
 * Tells `<Advanced>` and `useAdvanced()` below it which mode `of` is in;
 * Simple when it does not say. A switch cross-fades the page (the class
 * `fade-transition` is on `<html>` meanwhile), and `<html>` carries
 * `data-mode` for tests and screenshots, never for styles.
 */
export function ModeProvider({
  of,
  children,
}: {
  of: {readonly mode?: Mode};
  children: React.ReactNode;
}) {
  const wanted = of.mode === 'advanced';
  const [advanced, setAdvanced] = useState(wanted);

  useEffect(() => {
    if (wanted === advanced) return;
    const apply = () => flushSync(() => setAdvanced(wanted));
    if (!document.startViewTransition) return apply();
    const root = document.documentElement;
    root.classList.add('fade-transition');
    void document
      .startViewTransition(apply)
      .finished.finally(() => root.classList.remove('fade-transition'));
  }, [wanted, advanced]);

  useEffect(() => {
    document.documentElement.dataset.mode = advanced ? 'advanced' : 'simple';
  }, [advanced]);

  return <AdvancedContext value={advanced}>{children}</AdvancedContext>;
}

/**
 * Whether the person is in Advanced, for data rather than JSX: filter nav
 * items, tabs, columns, menu items and palette actions marked `advanced`
 * once, where the list is rendered.
 */
export function useAdvanced(): boolean {
  return useContext(AdvancedContext);
}

/**
 * Renders its children in Advanced only, and `fallback` (the Simple wording
 * of the same slot, if it has one) in Simple. Absent, not disabled or
 * hidden: in Simple the children are not in the page at all.
 */
export function Advanced({
  children,
  fallback = null,
}: {
  children: React.ReactNode;
  fallback?: React.ReactNode;
}) {
  return useAdvanced() ? children : fallback;
}

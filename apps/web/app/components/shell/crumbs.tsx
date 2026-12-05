import {createContext, useContext, useEffect} from 'react';
import {createPortal} from 'react-dom';

export interface Crumb {
  label: string;
  to?: string;
}

export const CrumbsContext = createContext<(crumbs: Crumb[]) => void>(() => {});

/** Where a page's actions go: the right end of the top bar. */
export const ActionsSlotContext = createContext<HTMLElement | null>(null);

/**
 * Sets the top bar's title, and the document's, for this page. The top bar
 * is the page title: pages have no heading of their own. Earlier crumbs
 * are the way back (`Modules`, then `Voice`).
 */
export function useCrumbs(...crumbs: Crumb[]) {
  const setCrumbs = useContext(CrumbsContext);
  const key = JSON.stringify(crumbs);
  useEffect(() => {
    const next: Crumb[] = JSON.parse(key);
    setCrumbs(next);
    document.title = `${next.at(-1)?.label ?? 'Bloom'} · Bloom`;
  }, [key, setCrumbs]);
}

/** Puts a page's one or two actions in the top bar, at its right end. */
export function TopBarActions({children}: {children: React.ReactNode}) {
  const slot = useContext(ActionsSlotContext);
  return slot ? createPortal(children, slot) : null;
}

import {createContext, useContext, useEffect} from 'react';
import {createPortal} from 'react-dom';

export interface Crumb {
  label: string;
  to?: string;
}

export const CrumbsContext = createContext<(crumbs: Crumb[]) => void>(() => {});

// The document's title: the page's name, after how many chats need the
// person, as "(2) Models · Bloom".
let pageLabel = 'Bloom';
let waiting = 0;
const showTitle = () => {
  document.title = `${waiting ? `(${waiting}) ` : ''}${pageLabel} · Bloom`;
};

/** Counts the chats that need the person in the document's title. */
export function useWaitingCount(count: number) {
  useEffect(() => {
    waiting = count;
    showTitle();
  }, [count]);
}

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
    pageLabel = next.at(-1)?.label ?? 'Bloom';
    showTitle();
  }, [key, setCrumbs]);
}

/** Puts a page's one or two actions in the top bar, at its right end. */
export function TopBarActions({children}: {children: React.ReactNode}) {
  const slot = useContext(ActionsSlotContext);
  return slot ? createPortal(children, slot) : null;
}

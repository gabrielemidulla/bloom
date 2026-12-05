import {createContext, useContext, useEffect} from 'react';

export interface Crumb {
  label: string;
  to?: string;
}

export const CrumbsContext = createContext<(crumbs: Crumb[]) => void>(() => {});

/** Sets the top bar's breadcrumbs and the document title for this page. */
export function useCrumbs(...crumbs: Crumb[]) {
  const setCrumbs = useContext(CrumbsContext);
  const key = JSON.stringify(crumbs);
  useEffect(() => {
    const next: Crumb[] = JSON.parse(key);
    setCrumbs(next);
    document.title = `${next.at(-1)?.label ?? 'Bloom'} · Bloom`;
  }, [key, setCrumbs]);
}

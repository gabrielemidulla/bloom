import {createContext, useContext, useEffect, useState} from 'react';
import {flushSync} from 'react-dom';

export type ThemeChoice = 'light' | 'dark' | 'system';
export type ResolvedTheme = 'light' | 'dark';

const STORAGE_KEY = 'bloom.theme';
const DARK_QUERY = '(prefers-color-scheme: dark)';

/** Runs before first paint so the page never flashes the wrong theme. */
export const themeScript = `(function(){try{var t=localStorage.getItem('${STORAGE_KEY}')||'system';if(t==='dark'||(t==='system'&&matchMedia('${DARK_QUERY}').matches))document.documentElement.classList.add('dark')}catch(e){}})()`;

interface ThemeContextValue {
  theme: ThemeChoice;
  resolved: ResolvedTheme;
  setTheme(theme: ThemeChoice): void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

function systemTheme(): ResolvedTheme {
  return window.matchMedia(DARK_QUERY).matches ? 'dark' : 'light';
}

export function ThemeProvider({children}: {children: React.ReactNode}) {
  const [theme, setThemeState] = useState<ThemeChoice>(
    () => (localStorage.getItem(STORAGE_KEY) as ThemeChoice | null) ?? 'system',
  );
  const [system, setSystem] = useState(systemTheme);
  const resolved = theme === 'system' ? system : theme;

  useEffect(() => {
    const media = window.matchMedia(DARK_QUERY);
    const update = () => setSystem(systemTheme());
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);

  useEffect(() => {
    document.documentElement.classList.toggle('dark', resolved === 'dark');
  }, [resolved]);

  function setTheme(next: ThemeChoice) {
    localStorage.setItem(STORAGE_KEY, next);
    const root = document.documentElement;
    const apply = () => {
      flushSync(() => setThemeState(next));
      const dark = next === 'dark' || (next === 'system' && system === 'dark');
      root.classList.toggle('dark', dark);
    };
    if (!document.startViewTransition) return apply();
    // Cross-fade the whole page instead of letting each colour animate.
    root.classList.add('theme-transition');
    void document
      .startViewTransition(apply)
      .finished.finally(() => root.classList.remove('theme-transition'));
  }

  return (
    <ThemeContext value={{theme, resolved, setTheme}}>{children}</ThemeContext>
  );
}

export function useTheme(): ThemeContextValue {
  const value = useContext(ThemeContext);
  if (!value) throw new Error('useTheme needs a ThemeProvider.');
  return value;
}

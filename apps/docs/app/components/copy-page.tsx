import {useState} from 'react';

type State = 'idle' | 'copied' | 'failed';

const label: Record<State, string> = {
  idle: 'Copy page',
  copied: 'Copied',
  failed: "Couldn't copy",
};

/** Copies the page's markdown twin, ready to paste into an agent's chat. */
export function CopyPage({href}: {href: string}) {
  const [state, setState] = useState<State>('idle');

  const copy = async () => {
    try {
      const response = await fetch(href);
      if (!response.ok) throw new Error(String(response.status));
      await navigator.clipboard.writeText(await response.text());
      setState('copied');
    } catch {
      setState('failed');
    }
    window.setTimeout(() => setState('idle'), 1800);
  };

  const button =
    'rounded-full border border-fd-border px-3.5 py-1.5 text-sm ' +
    'text-fd-muted-foreground transition-colors hover:bg-fd-accent ' +
    'hover:text-fd-foreground';
  return (
    <div className="mb-6 flex flex-wrap items-center gap-2">
      <button type="button" className={button} aria-live="polite" onClick={() => void copy()}>
        {label[state]}
      </button>
      <a href={href} className={button}>
        View as Markdown
      </a>
    </div>
  );
}

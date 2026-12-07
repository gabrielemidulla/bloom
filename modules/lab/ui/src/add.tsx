import {Input, Popover, PopoverContent, PopoverTrigger} from '@bloom/ui';
import {useState} from 'react';

import type {NodeType} from './api';

const CATEGORIES: NodeType['category'][] = [
  'Models',
  'Text',
  'Numbers',
  'Pictures',
  'Masks',
  'Sampling',
];

/**
 * The searchable menu of node types. Typing filters by name and what a
 * node does; the arrows move through what is left, Enter adds.
 */
export function AddNode({
  types,
  open,
  onOpenChange,
  onAdd,
  children,
}: {
  types: NodeType[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAdd: (type: NodeType) => void;
  /** The trigger. */
  children: React.ReactNode;
}) {
  const [query, setQuery] = useState('');
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const found = types
    .filter(type =>
      words.every(word =>
        // ComfyUI's names find its nodes too: KSampler, CLIPTextEncode.
        `${type.title} ${type.description} ${type.category} ${(type.aliases ?? []).join(' ')}`
          .toLowerCase()
          .includes(word),
      ),
    )
    .sort(
      (a, b) => CATEGORIES.indexOf(a.category) - CATEGORIES.indexOf(b.category),
    );
  // Enter adds the node named so, or else the first one shown.
  const best =
    found.find(type =>
      type.title.toLowerCase().startsWith(query.trim().toLowerCase()),
    ) ?? found[0];

  function onKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const options = [
      ...event.currentTarget.querySelectorAll<HTMLElement>('[role="option"]'),
    ];
    if (!options.length) return;
    event.preventDefault();
    const at = options.indexOf(document.activeElement as HTMLElement);
    const step = event.key === 'ArrowDown' ? 1 : -1;
    const next = at < 0 ? (step > 0 ? 0 : options.length - 1) : at + step;
    options[(next + options.length) % options.length].focus();
  }

  return (
    <Popover
      open={open}
      onOpenChange={next => {
        onOpenChange(next);
        if (!next) setQuery('');
      }}
    >
      <PopoverTrigger asChild>{children}</PopoverTrigger>
      <PopoverContent align="end" className="w-80 p-2" onKeyDown={onKeyDown}>
        <Input
          aria-label="Find a node"
          placeholder="Find a node"
          value={query}
          autoFocus
          onChange={event => setQuery(event.target.value)}
          onKeyDown={event => {
            if (event.key === 'Enter' && best) onAdd(best);
          }}
        />
        <div role="listbox" aria-label="Nodes" className="mt-2 flex flex-col">
          {found.length === 0 && (
            <p className="px-3 py-6 text-center text-muted-foreground">
              No node does that yet.
            </p>
          )}
          {CATEGORIES.map(category => {
            const inCategory = found.filter(type => type.category === category);
            if (!inCategory.length) return null;
            return (
              <div key={category} role="group" aria-label={category}>
                <p className="px-3 pt-3 pb-1 text-xs font-medium text-muted-foreground">
                  {category}
                </p>
                {inCategory.map(type => (
                  <button
                    key={type.type}
                    type="button"
                    role="option"
                    aria-selected={false}
                    className="flex w-full flex-col rounded-(--radius-item) px-3 py-2 text-left outline-none transition-colors duration-(--duration-fast) hover:bg-accent focus-visible:bg-accent"
                    onClick={() => onAdd(type)}
                  >
                    <span className="font-medium">{type.title}</span>
                    <span className="text-caption text-muted-foreground">
                      {type.description}
                    </span>
                  </button>
                ))}
              </div>
            );
          })}
        </div>
      </PopoverContent>
    </Popover>
  );
}

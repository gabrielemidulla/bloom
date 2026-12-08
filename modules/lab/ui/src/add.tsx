import {
  Button,
  cn,
  Dialog,
  DialogClose,
  DialogDescription,
  DialogPanel,
  DialogTitle,
  Segmented,
} from '@bloom/ui';
import {usePhoneWidth} from '@bloom/ui/chat';
import {SearchIcon, XIcon} from 'lucide-react';
import {useEffect, useId, useRef, useState} from 'react';

import type {NodeType} from './api';
import {find, type NodeSet} from './palette';

const SETS = [
  {value: 'simple', label: 'Simple'},
  {value: 'advanced', label: 'Advanced'},
] as const;

const NAME: Record<NodeSet, string> = {simple: 'Simple', advanced: 'Advanced'};

// The set last chosen, for the next time the menu opens on this page.
let lastSet: NodeSet = 'simple';

/** A node's colour in the menu: what it gives, as its wires show it. */
function Dot({socket}: {socket?: string | null}) {
  return (
    <span
      aria-hidden
      className={cn(
        'size-2.5 shrink-0 rounded-full',
        !socket && 'bg-muted-foreground/40',
      )}
      style={socket ? {backgroundColor: `var(--socket-${socket})`} : undefined}
    />
  );
}

/**
 * The menu of node types, as in ComfyUI: a search, the nodes of one set
 * grouped by category, and what the highlighted one does. The arrows move
 * the highlight, Enter adds.
 */
export function AddNode({
  types,
  open,
  onOpenChange,
  onAdd,
}: {
  types: NodeType[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAdd: (type: NodeType) => void;
}) {
  const phone = usePhoneWidth(document.documentElement);
  const [query, setQuery] = useState('');
  const [set, setSet] = useState<NodeSet>(lastSet);
  // The row the pointer or the arrows chose; until then, the best match.
  const [picked, setPicked] = useState<string | null>(null);
  const added = useRef(false);
  const search = useRef<HTMLInputElement>(null);
  const id = useId();
  const found = find(types, query, set);
  const at = found.rows.findIndex(type => type.type === picked);
  const active = at < 0 ? found.best : at;
  const highlighted = found.rows[active];
  const other: NodeSet = set === 'simple' ? 'advanced' : 'simple';

  function reveal(type: NodeType | undefined) {
    if (!type) return;
    document
      .getElementById(`${id}-${type.type}`)
      ?.scrollIntoView({block: 'nearest'});
  }

  // A new search or set shows its best row. Hovering never scrolls: the
  // list would move under the pointer.
  useEffect(() => reveal(found.rows[found.best]), [query, set]);

  function choose(next: NodeSet) {
    lastSet = next;
    setSet(next);
    setPicked(null);
    // Typing goes on in the search after a click; the arrows on the
    // switch move its own focus after this.
    search.current?.focus();
  }

  function add(type: NodeType) {
    added.current = true;
    // The menu is closed by the canvas, not through onOpenChange: it opens
    // again with an empty search.
    setQuery('');
    setPicked(null);
    onAdd(type);
  }

  function onKeyDown(event: React.KeyboardEvent) {
    const count = found.rows.length;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!count) return;
      const step = event.key === 'ArrowDown' ? 1 : -1;
      const next = found.rows[(active + step + count) % count];
      setPicked(next.type);
      reveal(next);
    } else if (
      event.key === 'Enter' &&
      // Enter that ends composing a word with an input method is not a pick.
      !event.nativeEvent.isComposing &&
      highlighted
    ) {
      event.preventDefault();
      add(highlighted);
    }
  }

  const switcher = found.elsewhere > 0 && (
    <button
      type="button"
      onClick={() => choose(other)}
      className={cn(
        'rounded-full px-3 py-1.5 text-caption text-muted-foreground transition-colors duration-(--duration-fast) ease-out hover:bg-accent hover:text-foreground',
        found.rows.length && 'mx-1 mt-2 self-start',
      )}
    >
      {found.elsewhere} more in {NAME[other]}
    </button>
  );

  const list = (
    <div id={`${id}-list`} role="listbox" aria-label={`${NAME[set]} nodes`}>
      {found.groups.map(group => (
        <div
          key={group.category}
          role="group"
          aria-labelledby={`${id}-${group.category}`}
        >
          <p
            id={`${id}-${group.category}`}
            className="px-3 pt-3 pb-1.5 text-xs font-medium text-muted-foreground"
          >
            {group.category}
          </p>
          {group.types.map(type => (
            <div
              key={type.type}
              id={`${id}-${type.type}`}
              role="option"
              aria-selected={type === highlighted}
              onMouseMove={() => setPicked(type.type)}
              onClick={() => add(type)}
              className={cn(
                'flex cursor-pointer gap-3 rounded-lg px-3 transition-colors duration-(--duration-fast) ease-out',
                phone ? 'items-baseline py-2.5' : 'h-9 items-center',
                type === highlighted && 'bg-accent',
              )}
            >
              <Dot socket={type.outputs?.[0]?.type} />
              {phone ? (
                <span className="flex min-w-0 flex-col">
                  <span className="font-medium">{type.title}</span>
                  <span className="text-caption text-muted-foreground">
                    {type.description}
                  </span>
                </span>
              ) : (
                <span className="truncate">{type.title}</span>
              )}
            </div>
          ))}
        </div>
      ))}
    </div>
  );

  return (
    <Dialog
      open={open}
      onOpenChange={next => {
        onOpenChange(next);
        if (next) return;
        setQuery('');
        setPicked(null);
      }}
    >
      <DialogPanel
        aria-describedby={`${id}-about`}
        onOpenAutoFocus={() => {
          added.current = false;
        }}
        // The node just added takes the focus, not the button that opened
        // the menu.
        onCloseAutoFocus={event => added.current && event.preventDefault()}
        className={cn(
          'fixed z-50 flex flex-col overflow-hidden border bg-popover shadow-lg outline-none data-[state=closed]:motion-exit data-[state=open]:motion-enter',
          phone
            ? 'inset-0 data-[state=open]:slide-in-from-bottom-4'
            : 'top-1/2 left-1/2 h-[min(32.5rem,calc(100dvh-4rem))] w-[calc(100%-4rem)] max-w-190 -translate-1/2 rounded-2xl data-[state=closed]:zoom-out-[0.98] data-[state=open]:zoom-in-[0.98]',
        )}
      >
        <DialogTitle className="sr-only">Add a node</DialogTitle>
        <DialogDescription id={`${id}-about`} className="sr-only">
          Type to find a node. The arrows move through the list and Enter adds
          the one highlighted. Simple and Advanced nodes are listed apart.
        </DialogDescription>
        <div
          className={cn(
            'flex shrink-0 gap-3 border-b px-4',
            phone
              ? 'flex-col pt-[env(safe-area-inset-top)] pb-3'
              : 'items-center',
          )}
        >
          <div className="flex min-w-0 flex-1 items-center gap-3">
            <SearchIcon className="size-4 shrink-0 text-muted-foreground" />
            <input
              ref={search}
              autoFocus
              aria-label="Find a node"
              placeholder="Find a node"
              value={query}
              onChange={event => {
                setQuery(event.target.value);
                setPicked(null);
              }}
              onKeyDown={onKeyDown}
              role="combobox"
              aria-expanded
              aria-controls={`${id}-list`}
              aria-activedescendant={
                highlighted ? `${id}-${highlighted.type}` : undefined
              }
              className="h-14 min-w-0 flex-1 bg-transparent text-body outline-none placeholder:text-muted-foreground"
            />
            {/* A phone has no Escape, and the menu covers the canvas. */}
            {phone && (
              <DialogClose asChild>
                <Button variant="ghost" size="icon" aria-label="Close">
                  <XIcon />
                </Button>
              </DialogClose>
            )}
          </div>
          <Segmented
            aria-label="Nodes"
            options={SETS}
            value={set}
            onChange={choose}
            className="sm:w-52"
          />
        </div>
        {found.rows.length === 0 ? (
          // Nothing to describe: what was not found, across the whole body.
          <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 p-6 text-center">
            {list}
            <p className="text-muted-foreground">
              {found.elsewhere
                ? `No ${set} node does that.`
                : 'No node does that yet.'}
            </p>
            {switcher}
          </div>
        ) : (
          <div className="flex min-h-0 flex-1">
            <div
              className={cn(
                'flex min-h-0 flex-col overflow-y-auto p-2',
                phone ? 'flex-1' : 'w-70 shrink-0 border-r',
              )}
            >
              {list}
              {switcher}
            </div>
            {!phone && (
              <div className="min-w-0 flex-1 overflow-y-auto p-6">
                {highlighted && <About type={highlighted} />}
              </div>
            )}
          </div>
        )}
      </DialogPanel>
    </Dialog>
  );
}

/** What a node does, takes and gives. */
function About({type}: {type: NodeType}) {
  const takes = (type.inputs ?? []).filter(input => input.type);
  const gives = type.outputs ?? [];
  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-col gap-1.5">
        <h3 className="text-lg font-semibold tracking-tight">{type.title}</h3>
        <p className="text-muted-foreground">{type.description}</p>
      </div>
      {[
        {label: 'Takes', sockets: takes},
        {label: 'Gives', sockets: gives},
      ].map(
        ({label, sockets}) =>
          sockets.length > 0 && (
            <div key={label} className="flex flex-col gap-1.5">
              <p className="text-xs font-medium text-muted-foreground">
                {label}
              </p>
              <ul className="flex flex-col gap-1">
                {sockets.map(socket => (
                  <li key={socket.name} className="flex items-center gap-2.5">
                    <Dot socket={socket.type} />
                    {socket.label}
                  </li>
                ))}
              </ul>
            </div>
          ),
      )}
      {type.aliases && type.aliases.length > 0 && (
        <p className="text-caption text-muted-foreground">
          ComfyUI: {type.aliases.join(', ')}
        </p>
      )}
    </div>
  );
}

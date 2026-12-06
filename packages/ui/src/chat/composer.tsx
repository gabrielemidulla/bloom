import {ArrowUpIcon, BrainIcon, SquareIcon} from 'lucide-react';
import {useEffect, useState} from 'react';

import {cn} from '../cn';
import {Tooltip} from '../components/tooltip';

/**
 * Where the composer docks, in a chat and on Home alike. The host (Home)
 * and the chat's page lay it out from these, so a composer handed from one
 * to the other lands exactly on the other's.
 */
export const DOCK = {
  /** The composer's and the reading column's width, `max-w-3xl`. */
  width: '48rem',
  /** Narrower content than this is laid out as on a phone. */
  phoneBelow: 640,
  /** From the bottom of the content area to the composer. */
  inset: '1.5rem',
  phoneInset: 'calc(0.75rem + env(safe-area-inset-bottom))',
  /** Space beside the composer when the content area is narrow. */
  gutter: '1.5rem',
  phoneGutter: '1rem',
  /** The host's top bar, which a chat's page scrolls under. */
  topBar: '3.5rem',
} as const;

/** Whether `element` (the content area) is as narrow as a phone. */
export function usePhoneWidth(element: HTMLElement | null): boolean {
  const [phone, setPhone] = useState(false);
  useEffect(() => {
    if (!element) return;
    const observer = new ResizeObserver(([entry]) =>
      setPhone(entry.contentRect.width < DOCK.phoneBelow),
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [element]);
  return phone;
}

/**
 * The composer's place at the bottom of the content area, centred. Its
 * parent is the content area, positioned.
 */
export function ComposerDock({
  phone,
  className,
  children,
  ...props
}: Omit<React.ComponentProps<'div'>, 'style'> & {phone: boolean}) {
  return (
    <div
      className={cn(
        'pointer-events-none absolute inset-x-0 bottom-0 flex justify-center',
        className,
      )}
      style={{
        paddingInline: phone ? DOCK.phoneGutter : DOCK.gutter,
        paddingBottom: phone ? DOCK.phoneInset : DOCK.inset,
      }}
      {...props}
    >
      <div
        className="pointer-events-auto relative w-full"
        style={{maxWidth: DOCK.width}}
      >
        {children}
      </div>
    </div>
  );
}

/** A control in the composer's toolbar: 36 px, quiet, a pill. */
export function ComposerControl({
  className,
  label,
  pressed,
  ...props
}: React.ComponentProps<'button'> & {
  /** Its tooltip, and its name when it shows only an icon. */
  label?: string;
  pressed?: boolean;
}) {
  const button = (
    <button
      type="button"
      aria-label={label}
      aria-pressed={pressed}
      className={cn(
        'hit-area inline-flex h-9 min-w-9 shrink-0 items-center justify-center gap-1.5 rounded-full px-2.5 text-caption text-muted-foreground transition-colors duration-(--duration-fast) hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-50 [&_svg]:size-4 [&_svg]:shrink-0',
        pressed && 'bg-accent text-foreground',
        className,
      )}
      {...props}
    />
  );
  return label ? <Tooltip label={label}>{button}</Tooltip> : button;
}

/** "Think longer": only for a model that reasons. */
export function ThinkToggle({
  on,
  onChange,
}: {
  on: boolean;
  onChange: (on: boolean) => void;
}) {
  return (
    <ComposerControl
      label="Think longer"
      pressed={on}
      onClick={() => onChange(!on)}
    >
      <BrainIcon />
    </ComposerControl>
  );
}

const SWAP =
  'absolute inset-0 m-auto transition-[opacity,transform] duration-(--duration-fast) ease-out';

/** The send button, which is the stop button while the assistant works. */
function SendButton({
  mode,
  disabled,
}: {
  mode: 'send' | 'stop';
  disabled: boolean;
}) {
  const stop = mode === 'stop';
  const button = (
    <button
      type="submit"
      aria-label={stop ? 'Stop' : 'Send'}
      disabled={disabled}
      className={cn(
        'hit-area relative flex size-9 shrink-0 items-center justify-center rounded-full transition-colors duration-(--duration-fast) active:scale-[0.96]',
        disabled
          ? 'bg-muted text-muted-foreground'
          : 'bg-primary text-primary-foreground hover:bg-primary/88',
      )}
    >
      <ArrowUpIcon
        aria-hidden
        className={cn(SWAP, 'size-4.5', stop && 'scale-80 opacity-0')}
      />
      <SquareIcon
        aria-hidden
        className={cn(
          SWAP,
          'size-3 fill-current',
          !stop && 'scale-80 opacity-0',
        )}
      />
    </button>
  );
  return disabled ? (
    button
  ) : (
    <Tooltip label={stop ? 'Stop' : 'Send'}>{button}</Tooltip>
  );
}

const touchScreen = () => matchMedia('(pointer: coarse)').matches;

/**
 * Where the person writes, on Home and in a chat. Enter sends, Shift+Enter
 * makes a new line (on a touch screen Enter does, and the button sends),
 * ⌘/Ctrl+Enter sends everywhere. While the assistant works the empty
 * composer's button stops it, as Esc does; with text typed it sends, and a
 * second button stops.
 */
export function Composer({
  value,
  onValueChange,
  onSend,
  placeholder,
  working = false,
  onStop,
  onEditLast,
  lines = 1,
  disabled = false,
  notice,
  attachments,
  tools,
  note,
  autoFocus,
  textareaRef,
  label = 'Message',
  className,
}: {
  value: string;
  onValueChange: (value: string) => void;
  onSend: (text: string) => void;
  placeholder: string;
  /** The assistant is answering. */
  working?: boolean;
  onStop?: () => void;
  /** ↑ in the empty composer: edit the last message. */
  onEditLast?: () => void;
  /** How many lines it shows before anything is typed: 1, or 3 on Home. */
  lines?: 1 | 3;
  disabled?: boolean;
  /** Said in place of the placeholder, why it cannot be used now. */
  notice?: React.ReactNode;
  /** What is sent with the text, such as pictures, above it. */
  attachments?: React.ReactNode;
  /** The toolbar's controls, left of the send button. */
  tools?: React.ReactNode;
  /**
   * A line that must stay readable, such as where a cloud model sends what
   * is typed: after the tools, or on a phone on its own line above them.
   */
  note?: React.ReactNode;
  autoFocus?: boolean;
  textareaRef?: React.Ref<HTMLTextAreaElement>;
  /** Its name for screen readers. */
  label?: string;
  className?: string;
}) {
  const text = value.trim();
  const stopOnly = working && !text;

  function submit(event?: React.FormEvent) {
    event?.preventDefault();
    if (disabled) return;
    if (stopOnly) return onStop?.();
    if (text) onSend(text);
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    // Enter mid-composition picks a character in an IME; it does not send.
    if (event.nativeEvent.isComposing) return;
    if (event.key === 'Enter') {
      const command = event.metaKey || event.ctrlKey;
      if (command || (!event.shiftKey && !touchScreen())) {
        event.preventDefault();
        if (text) submit();
      }
    } else if (event.key === 'Escape') {
      if (working) onStop?.();
      else event.currentTarget.blur();
    } else if (event.key === 'ArrowUp' && !value && onEditLast) {
      event.preventDefault();
      onEditLast();
    }
  }

  return (
    <form
      onSubmit={submit}
      onClick={event => {
        if (event.target === event.currentTarget) {
          event.currentTarget.querySelector('textarea')?.focus();
        }
      }}
      className={cn(
        'flex flex-col rounded-(--radius-composer) border bg-card text-card-foreground shadow-sm transition-colors duration-(--duration-fast) focus-within:border-foreground/25',
        className,
      )}
    >
      {attachments && (
        <div className="flex flex-wrap gap-2 px-3.5 pt-3.5">{attachments}</div>
      )}
      {notice ? (
        <div
          className={cn(
            'flex items-center gap-2.5 px-4.5 pt-3.5 text-body leading-6',
            lines === 3 && 'min-h-21.5',
          )}
        >
          {notice}
        </div>
      ) : (
        <textarea
          ref={textareaRef}
          value={value}
          disabled={disabled}
          autoFocus={autoFocus}
          maxLength={32000}
          aria-label={label}
          placeholder={placeholder}
          onChange={event => onValueChange(event.target.value)}
          onKeyDown={onKeyDown}
          className={cn(
            'block max-h-[40dvh] w-full resize-none bg-transparent px-4.5 pt-3.5 text-body leading-6 outline-none field-sizing-content placeholder:text-muted-foreground disabled:cursor-not-allowed',
            lines === 3 ? 'min-h-21.5' : 'min-h-9.5',
          )}
        />
      )}
      <div className="flex min-h-14 items-center gap-1 p-2.5 max-sm:flex-wrap">
        {/* On a phone the tools take the line from a zero basis, so a long
            model name truncates instead of wrapping Send onto a line of
            its own. */}
        <div className="flex min-w-0 items-center gap-1 max-sm:flex-1">
          {tools}
        </div>
        {note && (
          <div className="flex min-w-0 px-1 max-sm:order-first max-sm:basis-full max-sm:px-2.5">
            {note}
          </div>
        )}
        <div className="sm:flex-1" />
        {working && text && (
          <ComposerControl label="Stop" onClick={onStop}>
            <SquareIcon className="size-3! fill-current" />
          </ComposerControl>
        )}
        <SendButton
          mode={stopOnly ? 'stop' : 'send'}
          disabled={disabled || (!text && !working)}
        />
      </div>
    </form>
  );
}

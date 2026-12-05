import {cn} from '~/lib/utils';

/** A quiet bar: memory in use, a download. `value` is 0–1. */
function Progress({
  value,
  label,
  className,
}: {
  value: number;
  label: string;
  className?: string;
}) {
  const clamped = Math.min(1, Math.max(0, value));
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuenow={Math.round(clamped * 100)}
      aria-valuemin={0}
      aria-valuemax={100}
      className={cn('h-1.5 overflow-hidden rounded-full bg-muted', className)}
    >
      <div
        className="h-full origin-left rounded-full bg-primary transition-transform duration-(--duration-slow)"
        style={{transform: `scaleX(${clamped})`}}
      />
    </div>
  );
}

export {Progress};

import {cn} from '../cn';
import {markOf, type MarkModel} from './mark-of';
import {MARKS} from './marks';

// The plate is the list item's shape at every size (12 px corners at 40),
// and the mark about 55% of its side.
const SIZES = {
  40: 'size-10 p-[0.5625rem] text-body',
  20: 'size-5 p-1 text-tiny',
  16: 'size-4 p-[0.1875rem] text-tiny',
};

// A mark too pale for the light plate sits on a dark one; dark's is dark.
const PALE = new Set<string>(['gemma']);

/**
 * A model's mark: its family's or maker's logo, in its own colours, on a
 * muted plate; the maker's first letter on the same plate when the catalog
 * names no maker's mark. For cloud providers too. 40 in lists, 20 inline
 * (chips, menus, selects), 16 in a caption. Always beside the model's
 * name: the mark alone is decoration. Never tinted, never on art.
 */
function ModelMark({
  model,
  size = 40,
  className,
}: {
  model: MarkModel;
  size?: 40 | 20 | 16;
  className?: string;
}) {
  const face = markOf(model);
  const plate = cn(
    'inline-flex shrink-0 items-center justify-center rounded-[30%] bg-muted leading-none select-none',
    SIZES[size],
    className,
  );
  if ('letter' in face) {
    return (
      <span
        aria-hidden
        data-mark=""
        className={cn(plate, 'font-medium text-muted-foreground')}
      >
        {face.letter}
      </span>
    );
  }
  const {label, Mark} = MARKS[face.mark];
  const maker = model.maker?.name;
  return (
    <span
      role="img"
      aria-label={!maker || maker === label ? label : `${label}, by ${maker}`}
      data-mark={face.mark}
      className={cn(
        plate,
        PALE.has(face.mark) && 'bg-foreground dark:bg-muted',
      )}
    >
      <Mark aria-hidden className="size-full" />
    </span>
  );
}

export {ModelMark};
export {MAKER_MARKS, markOf, type MarkModel} from './mark-of';

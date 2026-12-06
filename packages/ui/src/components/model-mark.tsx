import {cn} from '../cn';
import {markOf, type MarkModel} from './mark-of';
import {MARKS} from './marks';

// The mark about 55 to 60% of its plate's side.
const SIZES = {
  40: 'size-10 p-2.25 text-body',
  20: 'size-5 p-1 text-tiny',
  16: 'size-4 p-0.75 text-tiny',
};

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
    'inline-flex shrink-0 items-center justify-center rounded-(--radius-mark) bg-muted leading-none select-none',
    SIZES[size],
    className,
  );
  // Decoration: the name is always beside it, so it is never read out.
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
  const {Mark} = MARKS[face.mark];
  return (
    <span aria-hidden data-mark={face.mark} className={plate}>
      <Mark className="size-full" />
    </span>
  );
}

export {ModelMark};
export {MAKER_MARKS, markOf, type MarkModel} from './mark-of';

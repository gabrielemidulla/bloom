import {clsx, type ClassValue} from 'clsx';
import {extendTailwindMerge} from 'tailwind-merge';

// Bloom's type scale (theme.css `--text-*`) is unknown to tailwind-merge,
// which would read `text-caption` as a colour and drop the real one.
// In Tailwind v4 a `leading-*` wins over a font size's own line height in
// either order, so a size must not knock out a leading (`text-sm/6` still
// does, through tailwind-merge's postfix rule).
const twMerge = extendTailwindMerge({
  override: {conflictingClassGroups: {'font-size': []}},
  extend: {
    classGroups: {
      'font-size': [
        {
          text: [
            'tiny',
            'caption',
            'label',
            'body',
            'lead',
            'title',
            'display',
          ],
        },
      ],
    },
  },
});

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

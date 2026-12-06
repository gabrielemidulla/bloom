import {clsx, type ClassValue} from 'clsx';
import {extendTailwindMerge} from 'tailwind-merge';

// Bloom's type scale (theme.css `--text-*`) is unknown to tailwind-merge,
// which would read `text-caption` as a colour and drop the real one.
const twMerge = extendTailwindMerge({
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

import {InfoIcon} from 'lucide-react';

import {Button} from './button';
import {Popover, PopoverContent, PopoverTrigger} from './popover';

/**
 * An "i" beside a label or a row of controls that opens its explanation;
 * the button and the popover are both named "About <about>". A popover,
 * not a tooltip: a phone has no hover, and the text is read, not glanced
 * at.
 */
function InfoHint({
  about,
  children,
}: {
  about: string;
  children: React.ReactNode;
}) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={`About ${about}`}
          className="size-6 shrink-0 text-muted-foreground hover:text-foreground data-[state=open]:bg-accent data-[state=open]:text-foreground"
        >
          <InfoIcon className="size-3.5" />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        side="top"
        align="start"
        aria-label={`About ${about}`}
        className="w-72 px-3.5 py-3 text-caption"
      >
        {children}
      </PopoverContent>
    </Popover>
  );
}

export {InfoHint};

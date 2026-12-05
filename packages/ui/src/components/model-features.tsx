import {
  BracesIcon,
  BrainIcon,
  EyeIcon,
  LanguagesIcon,
  WrenchIcon,
} from 'lucide-react';

import {cn} from '../cn';
import {Tooltip} from './tooltip';

// Catalog features people choose by, in the order they are shown.
const FEATURES: Record<
  string,
  {label: string; icon: React.ComponentType<{className?: string}>}
> = {
  vision: {label: 'Reads images', icon: EyeIcon},
  tools: {label: 'Uses tools', icon: WrenchIcon},
  reasoning: {label: 'Reasons step by step', icon: BrainIcon},
  json_schema: {label: 'Structured output', icon: BracesIcon},
  multilingual: {label: 'Multilingual', icon: LanguagesIcon},
};

/**
 * A model's catalog features as quiet 14 px glyphs, each named by its
 * tooltip. Features without a glyph are left out.
 */
function ModelFeatures({
  features,
  className,
}: {
  features: string[];
  className?: string;
}) {
  const shown = Object.keys(FEATURES).filter(name => features.includes(name));
  if (shown.length === 0) return null;
  return (
    <span
      className={cn('flex items-center gap-2 text-muted-foreground', className)}
    >
      {shown.map(name => {
        const {label, icon: Icon} = FEATURES[name];
        return (
          <Tooltip key={name} label={label}>
            <span aria-label={label} role="img" className="flex">
              <Icon className="size-3.5" />
            </span>
          </Tooltip>
        );
      })}
    </span>
  );
}

export {ModelFeatures};

import {ChevronDownIcon, CloudIcon} from 'lucide-react';

import type {SlotModels} from '../bridge/protocol';
import {cn} from '../cn';
import {MakerLogo} from '../components/brand-logo';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '../components/dropdown-menu';
import {ModelFeatures} from '../components/model-features';

const CHIP =
  'hit-area inline-flex h-9 min-w-0 shrink items-center gap-1.5 rounded-full px-2.5 text-caption text-muted-foreground';

/**
 * The composer's model: its mark and name. With leave to change it, a menu
 * of the downloaded models that fit and the cloud models offered, which
 * are marked; without, a quiet label.
 */
export function ModelChip({
  models,
  onChange,
  onManage,
}: {
  models: SlotModels;
  onChange: (variant: string) => void;
  /** "Manage models": the dashboard's Models page. */
  onManage: () => void;
}) {
  const {current} = models;
  if (!current) return null;
  const face = (
    <>
      <MakerLogo model={current} variant="bare" />
      <span className="truncate">{current.name}</span>
    </>
  );
  if (!models.canChange) return <span className={CHIP}>{face}</span>;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        aria-label={`Model: ${current.name}`}
        className={cn(
          CHIP,
          'transition-colors duration-(--duration-fast) outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:bg-accent data-[state=open]:text-foreground',
        )}
      >
        {face}
        <ChevronDownIcon className="size-3 shrink-0" />
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side="top"
        align="start"
        className="w-80 max-w-[calc(100vw-2rem)] rounded-(--radius-card)"
      >
        {/* A slot's model is bound for everyone who uses the module. */}
        <DropdownMenuLabel>Bloom’s model, for everyone</DropdownMenuLabel>
        <DropdownMenuRadioGroup
          value={current.variant}
          onValueChange={onChange}
        >
          {models.choices.map(model => (
            <DropdownMenuRadioItem
              key={model.variant}
              value={model.variant}
              className="h-11"
            >
              <MakerLogo model={model} size={28} />
              <span className="min-w-0 flex-1 truncate">{model.name}</span>
              {model.remote && (
                <CloudIcon
                  role="img"
                  aria-label={`Leaves this machine · ${model.remote.provider}`}
                  className="size-3.5 shrink-0 text-muted-foreground"
                />
              )}
              <ModelFeatures
                features={model.features.filter(
                  name => name === 'tools' || name === 'reasoning',
                )}
              />
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={onManage}>Manage models</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

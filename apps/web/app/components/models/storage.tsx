import {HardDriveIcon} from 'lucide-react';
import {toast} from 'sonner';

import {Badge, Button, ModelMark, useAdvanced, useConfirm} from '@bloom/ui';
import {EmptyState, SectionLabel} from '@bloom/ui/page';
import {
  DownloadProgress,
  SkeletonRows,
  sizeOf,
  UsedBy,
  useVariantStates,
  VariantMenu,
  variantName,
} from '~/components/models/parts';
import {QueryView} from '~/components/states';
import {
  useCan,
  useCatalog,
  useReclaimStorage,
  useStartDownload,
  useStorage,
} from '~/data/queries';
import type {Storage} from '~/data/types';
import {formatBytes} from '~/lib/format';

/** Under this, freeing space is not worth a button. */
const WORTH_FREEING = 1_000_000;

/** Models, everything else and free space, as one bar with its legend. */
function DiskBar({data}: {data: Storage}) {
  const other = Math.max(
    0,
    data.disk_total_bytes - data.disk_free_bytes - data.used_bytes,
  );
  const parts = [
    {label: 'Models', bytes: data.used_bytes, className: 'bg-primary'},
    {label: 'Other', bytes: other, className: 'bg-muted-foreground/45'},
    {label: 'Free', bytes: data.disk_free_bytes, className: 'bg-foreground/10'},
  ];
  const total = Math.max(data.disk_total_bytes, 1);
  return (
    <div className="space-y-2.5">
      <div
        role="img"
        aria-label={parts
          .map(part => `${part.label} ${formatBytes(part.bytes)}`)
          .join(', ')}
        className="flex h-2 gap-0.5 overflow-hidden rounded-full"
      >
        {parts.map(part => (
          <span
            key={part.label}
            className={part.className}
            style={{flexGrow: part.bytes / total, minWidth: part.bytes ? 2 : 0}}
          />
        ))}
      </div>
      <p className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {parts.map(part => (
          <span key={part.label} className="flex items-center gap-1.5">
            <span className={`size-2 rounded-full ${part.className}`} />
            {part.label}
          </span>
        ))}
      </p>
    </div>
  );
}

/** What models take on disk, and space to win back. */
export function StorageTab() {
  const advanced = useAdvanced();
  const manage = useCan('models:manage');
  const storage = useStorage();
  const catalog = useCatalog().data;
  const reclaim = useReclaimStorage();
  const start = useStartDownload();
  const stateOf = useVariantStates();
  const confirm = useConfirm();

  async function free(bytes: number) {
    const confirmed = await confirm({
      title: `Free up ${formatBytes(bytes)}?`,
      message:
        'Deletes downloaded models nothing is assigned to. You can download them again any time.',
      confirmLabel: 'Delete unused models',
      destructive: true,
    });
    if (!confirmed) return;
    reclaim.mutate(undefined, {
      onSuccess: () => toast.success(`Freed ${formatBytes(bytes)}`),
    });
  }

  return (
    <QueryView query={storage} skeleton={<SkeletonRows count={3} plate={28} />}>
      {data => (
        <div className="space-y-8">
          <div className="space-y-6 rounded-(--radius-card) border bg-card p-(--space-card) shadow-xs">
            <div className="flex flex-wrap items-center justify-between gap-6">
              <dl className="flex flex-wrap gap-x-12 gap-y-5">
                {(
                  [
                    ['Models', data.used_bytes],
                    ['Free on disk', data.disk_free_bytes],
                  ] as const
                ).map(([label, bytes]) => (
                  <div key={label} className="space-y-1">
                    <dt className="text-caption text-muted-foreground">
                      {label}
                    </dt>
                    <dd className="text-2xl font-semibold tracking-tight tabular-nums">
                      {formatBytes(bytes)}
                    </dd>
                  </div>
                ))}
              </dl>
              {data.reclaimable_bytes < WORTH_FREEING ? (
                <span className="text-caption text-muted-foreground">
                  Nothing to free
                </span>
              ) : (
                manage && (
                  <Button
                    variant="secondary"
                    disabled={reclaim.isPending}
                    onClick={() => void free(data.reclaimable_bytes)}
                  >
                    Free up {formatBytes(data.reclaimable_bytes)}
                  </Button>
                )
              )}
            </div>
            <DiskBar data={data} />
          </div>
          <section>
            <SectionLabel icon={<HardDriveIcon />}>Downloaded</SectionLabel>
            {data.variants.length === 0 ? (
              <EmptyState
                icon={<HardDriveIcon />}
                title="No models downloaded"
                description="Pick one in the library, or turn on a module."
              />
            ) : (
              <>
                <div className="flex justify-end gap-4 pb-2 text-xs text-muted-foreground max-sm:hidden">
                  <span className="w-28">Used by</span>
                  <span className="w-20 text-right">Size</span>
                  <span className="w-8" />
                </div>
                <ul className="divide-y border-y">
                  {data.variants.map(item => {
                    const model = catalog?.models.find(
                      m => m.id === item.model,
                    );
                    const variant = model?.variants.find(
                      v => v.id === item.variant,
                    );
                    // The build is Advanced's business; Simple names the model.
                    const name =
                      model && variant
                        ? advanced
                          ? variantName(model, variant)
                          : model.name
                        : item.variant;
                    const state = variant && stateOf(variant);
                    return (
                      <li
                        key={item.variant}
                        className="flex min-h-15 flex-wrap items-center gap-x-4 gap-y-2 py-3"
                      >
                        <ModelMark model={model ?? {name}} />
                        <div className="min-w-0 flex-1 basis-40">
                          <p className="line-clamp-2 font-medium sm:truncate">
                            {name}
                          </p>
                          {item.complete && item.frees_bytes === 0 && (
                            <p className="text-caption text-muted-foreground">
                              Shares its files with another download
                            </p>
                          )}
                          {!item.complete && variant && (
                            <p className="flex flex-wrap items-center gap-x-2 text-caption text-muted-foreground tabular-nums">
                              <Badge variant="secondary">Partial</Badge>
                              {formatBytes(item.bytes)} of{' '}
                              {formatBytes(sizeOf(variant))}
                              {manage && state?.kind === 'partial' && (
                                <Button
                                  variant="link"
                                  size="sm"
                                  className="h-6 px-1"
                                  disabled={start.isPending}
                                  onClick={() => start.mutate(variant.id)}
                                >
                                  Resume
                                </Button>
                              )}
                            </p>
                          )}
                          {state?.kind === 'downloading' && (
                            <DownloadProgress download={state.download} />
                          )}
                        </div>
                        <span className="flex w-28 items-center max-sm:order-last max-sm:w-auto max-sm:pl-11">
                          {item.roles.length > 0 ? (
                            <UsedBy roles={item.roles} />
                          ) : (
                            <span className="text-caption text-muted-foreground">
                              Not in use
                            </span>
                          )}
                        </span>
                        <span className="w-20 text-right tabular-nums">
                          {formatBytes(item.bytes)}
                        </span>
                        <span className="flex w-8 justify-end">
                          {manage &&
                            model &&
                            variant &&
                            state?.kind !== 'downloading' && (
                              <VariantMenu
                                model={model}
                                variant={variant}
                                partial={!item.complete}
                              />
                            )}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              </>
            )}
          </section>
        </div>
      )}
    </QueryView>
  );
}

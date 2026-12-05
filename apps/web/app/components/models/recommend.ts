import type {Catalog, CatalogVariant, Hardware} from '~/data/types';

/** How well a build fits this machine: on a GPU, on the CPU, or not. */
export const FIT_RANK = {gpu: 2, cpu: 1, none: 0};

/** Builds in the order Bloom offers them: on a GPU first, then the best. */
export const byFit = (a: CatalogVariant, b: CatalogVariant) =>
  FIT_RANK[b.fit.kind] - FIT_RANK[a.fit.kind] || b.quality - a.quality;

/**
 * The model each default role's first fitting tier names, by role (e.g.
 * `chat.default`): what Bloom suggests for this machine, whatever an admin
 * has bound since. Nothing until the hardware is known.
 */
export function recommendedFor(
  catalog: Catalog,
  hw: Hardware | undefined,
): Map<string, string> {
  const picks = new Map<string, string>();
  if (!hw) return picks;
  const gb = (mb: number) => mb / 1024;
  const vram = Math.max(0, ...hw.gpus.map(gpu => gb(gpu.total_mb)));
  for (const [role, defaults] of Object.entries(catalog.roles)) {
    const tier = defaults.tiers.find(tier => {
      const model = catalog.models.find(m => m.id === tier.model);
      return (
        model &&
        vram >= (tier.min_vram_gb ?? 0) &&
        gb(hw.ram_total_mb) >= (tier.min_ram_gb ?? 0) &&
        (!tier.device || hw.devices.some(d => d.kind === tier.device)) &&
        model.variants.some(
          v =>
            v.fit.kind !== 'none' &&
            (!tier.device ||
              (tier.device === 'cpu') === (v.fit.kind === 'cpu')),
        )
      );
    });
    if (tier) picks.set(role, tier.model);
  }
  return picks;
}

/**
 * The chat build to download when there is none: the best fit of the chat
 * model Bloom recommends for this machine, as the Library marks it.
 */
export function chatBuildToGet(
  catalog: Catalog,
  hw: Hardware | undefined,
): CatalogVariant | undefined {
  const model = recommendedFor(catalog, hw).get('chat.default');
  return catalog.models
    .find(item => item.id === model)
    ?.variants.filter(variant => variant.fit.kind !== 'none')
    .sort(byFit)[0];
}

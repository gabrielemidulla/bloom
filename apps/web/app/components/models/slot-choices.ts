import type {SlotModel, SlotModels} from '@bloom/ui/protocol';
import type {
  Catalog,
  CatalogModel,
  Provider,
  Remote,
  RoleBinding,
} from '~/data/types';

import {byFit} from './recommend.ts';

const asSlotModel = (model: CatalogModel, variant: string): SlotModel => ({
  variant,
  model: model.id,
  name: model.name,
  logo: model.logo ?? 'huggingface',
  maker: model.maker ?? null,
  features: model.features ?? [],
  remote: null,
});

const remoteSlotModel = (remote: Remote, variant: string): SlotModel => ({
  variant,
  model: remote.model,
  name: remote.name,
  logo: remote.logo,
  maker: {name: remote.provider_name},
  features: remote.features,
  remote: {provider: remote.provider_name, host: remote.host},
});

/**
 * A module slot's model as a model chip shows it: what answers now (the
 * role's plan, else its capability's default) and, for someone who may
 * change it, each downloaded model that fits and serves the slot, then the
 * cloud models an admin offered (never for a `local_only` slot).
 */
export function slotModelsOf(
  catalog: Catalog,
  roles: RoleBinding[],
  providers: Provider[],
  slot: {
    role: string;
    capability: string;
    features?: string[];
    local_only?: boolean;
  },
  canChange: boolean,
): SlotModels {
  const own = roles.find(role => role.role === slot.role);
  const fallback = roles.find(
    role => role.role === `${slot.capability}.default`,
  );
  // A cloud binding is never shared through `.default`: a slot without its
  // own plan uses the local model the default would give it, or none.
  const plan =
    own?.plan ?? (fallback?.plan.remote ? undefined : fallback?.plan);
  const model = catalog.models.find(item => item.id === plan?.model);
  const current = plan?.remote
    ? remoteSlotModel(plan.remote, plan.variant ?? '')
    : model && plan?.variant
      ? asSlotModel(model, plan.variant)
      : null;
  const serves = (item: CatalogModel) =>
    item.capability === slot.capability &&
    (slot.features ?? []).every(name => item.features?.includes(name));
  const choices = canChange
    ? catalog.models.filter(serves).flatMap(item => {
        const usable = item.variants
          .filter(v => v.downloaded && v.fit.kind !== 'none')
          .sort(byFit);
        const pick =
          usable.find(v => v.id === current?.variant) ?? usable.at(0);
        return pick ? [asSlotModel(item, pick.id)] : [];
      })
    : [];
  const cloud =
    canChange && !slot.local_only
      ? providers.flatMap(provider =>
          provider.models
            .filter(
              item =>
                item.exposed &&
                // A worker no longer has it: it would only fail.
                !item.missing &&
                item.capability === slot.capability &&
                (slot.features ?? []).every(name =>
                  item.features.includes(name),
                ),
            )
            .map(item =>
              remoteSlotModel(
                {
                  provider: provider.id,
                  provider_name: provider.name,
                  kind: provider.kind,
                  model: item.model,
                  name: item.name,
                  host: provider.host,
                  logo: provider.logo,
                  capability: item.capability,
                  features: item.features,
                },
                item.variant,
              ),
            ),
        )
      : [];
  return {current, choices: [...choices, ...cloud], canChange};
}

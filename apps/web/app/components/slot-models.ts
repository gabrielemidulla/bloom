import type {SlotModel, SlotModels} from '@bloom/ui/protocol';
import {BridgeRefusal} from '~/bridge/audio-recorder';
import {useBindRole, useCan, useFetchModels} from '~/data/queries';
import type {Catalog, CatalogModel, Module, RoleBinding} from '~/data/types';

const asSlotModel = (model: CatalogModel, variant: string): SlotModel => ({
  variant,
  name: model.name,
  logo: model.logo ?? 'huggingface',
  maker: model.maker ?? null,
  features: model.features ?? [],
});

/**
 * A module slot's model as a model chip shows it: what answers now (the
 * role's plan, else its capability's default) and, for someone who may
 * change it, each downloaded model that fits and serves the slot.
 */
export function slotModelsOf(
  catalog: Catalog,
  roles: RoleBinding[],
  slot: {role: string; capability: string; features?: string[]},
  canChange: boolean,
): SlotModels {
  const plan = (
    roles.find(role => role.role === slot.role) ??
    roles.find(role => role.role === `${slot.capability}.default`)
  )?.plan;
  const model = catalog.models.find(item => item.id === plan?.model);
  const current =
    model && plan?.variant ? asSlotModel(model, plan.variant) : null;
  const serves = (item: CatalogModel) =>
    item.capability === slot.capability &&
    (slot.features ?? []).every(name => item.features?.includes(name));
  const choices = canChange
    ? catalog.models.filter(serves).flatMap(item => {
        const usable = item.variants
          .filter(v => v.downloaded && v.fit.kind !== 'none')
          .sort((a, b) => b.quality - a.quality);
        const pick =
          usable.find(v => v.id === current?.variant) ?? usable.at(0);
        return pick ? [asSlotModel(item, pick.id)] : [];
      })
    : [];
  return {current, choices, canChange};
}

/** A module's model slot, from its manifest. */
function slotOf(modules: Module[], moduleId: string, slot: string) {
  const declared = modules
    .find(module => module.id === moduleId)
    ?.models.find(item => item.slot === slot);
  if (!declared) {
    throw new BridgeRefusal(
      `The module declares no model slot called ${slot}.`,
      'unavailable',
    );
  }
  return {...declared, role: `${moduleId}.${slot}`};
}

/** The host's answers to `slotModels` and `setSlotModel`. */
export function useSlotModelsHost(moduleId: string) {
  const fetchModels = useFetchModels();
  const bind = useBindRole();
  // Binding a role picks its model for everyone: see ARCHITECTURE.md.
  const manage = useCan('models:manage');
  const choose = useCan('models:choose');
  const canChange = manage && choose;

  async function get(slot: string): Promise<SlotModels> {
    const [catalog, roles, modules] = await fetchModels();
    return slotModelsOf(
      catalog,
      roles,
      slotOf(modules, moduleId, slot),
      canChange,
    );
  }

  async function set(slot: string, variant: string): Promise<SlotModels> {
    const current = await get(slot);
    if (!canChange) {
      throw new BridgeRefusal(
        'Only people who may choose models may.',
        'denied',
      );
    }
    if (!current.choices.some(choice => choice.variant === variant)) {
      throw new BridgeRefusal(
        'That model is not downloaded, or does not fit.',
        'unavailable',
      );
    }
    await bind.mutateAsync({role: `${moduleId}.${slot}`, variant});
    return get(slot);
  }

  return {get, set};
}

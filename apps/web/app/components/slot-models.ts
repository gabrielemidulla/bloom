import {useConfirm} from '@bloom/ui';
import type {SlotModels} from '@bloom/ui/protocol';
import {BridgeRefusal} from '~/bridge/audio-recorder';
import {confirmCloud} from '~/components/models/cloud-consent';
import {slotModelsOf} from '~/components/models/slot-choices';
import {useBindRole, useCan, useFetchModels} from '~/data/queries';
import type {Module} from '~/data/types';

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
  const confirm = useConfirm();
  // Binding a role picks its model for everyone: see ARCHITECTURE.md.
  const manage = useCan('models:manage');
  const choose = useCan('models:choose');
  const canChange = manage && choose;

  async function get(slot: string): Promise<SlotModels> {
    const [catalog, roles, modules, providers] = await fetchModels();
    return slotModelsOf(
      catalog,
      roles,
      providers,
      slotOf(modules, moduleId, slot),
      canChange,
    );
  }

  async function set(slot: string, variant: string): Promise<SlotModels> {
    // A click or key in the page activates the host too; a page that asks
    // by itself, on load, has the person decide first.
    const gesture = navigator.userActivation?.isActive ?? false;
    const current = await get(slot);
    if (!canChange) {
      throw new BridgeRefusal(
        'Only people who may choose models may.',
        'denied',
      );
    }
    const choice = current.choices.find(item => item.variant === variant);
    if (!choice) {
      throw new BridgeRefusal(
        'That model is not downloaded, or does not fit.',
        'unavailable',
      );
    }
    const [, , modules] = await fetchModels();
    const name = modules.find(item => item.id === moduleId)?.name ?? moduleId;
    const agreed = choice.remote
      ? await confirmCloud(confirm, {
          provider: choice.remote.provider,
          host: choice.remote.host,
          modules: [name],
        })
      : gesture ||
        (await confirm({
          title: `${name} wants to use ${choice.name}`,
          message: 'For everyone who uses it. You can change it in Models.',
          confirmLabel: 'Use it',
        }));
    if (!agreed) throw new BridgeRefusal('Kept the model it had.', 'cancelled');
    await bind.mutateAsync({role: `${moduleId}.${slot}`, variant});
    return get(slot);
  }

  return {get, set};
}

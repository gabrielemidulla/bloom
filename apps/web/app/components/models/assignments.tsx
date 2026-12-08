import {CloudIcon, WaypointsIcon} from 'lucide-react';
import {useSearchParams} from 'react-router';

import {
  Button,
  LeavesMachine,
  ModelMark,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Tooltip,
  useConfirm,
} from '@bloom/ui';
import {EmptyState, SectionLabel} from '@bloom/ui/page';
import {capability} from '~/components/capability';
import {ModuleIcon} from '~/components/module-icon';
import {confirmCloud} from '~/components/models/cloud-consent';
import {
  SkeletonRows,
  sizeOf,
  useFit,
  variantName,
} from '~/components/models/parts';
import {QueryView} from '~/components/states';
import {
  useBindRole,
  useCan,
  useCatalog,
  useModules,
  useProviders,
  useRoles,
} from '~/data/queries';
import type {
  Catalog,
  CatalogModel,
  CatalogVariant,
  Module,
  Provider,
  RoleBinding,
} from '~/data/types';
import {formatBytes} from '~/lib/format';

const AUTOMATIC = 'automatic';

/** A model's mark and name, as a select shows it. */
function Named({
  model,
  variant,
}: {
  model: CatalogModel;
  variant: CatalogVariant;
}) {
  return (
    <span className="flex min-w-0 items-center gap-2.5">
      <ModelMark model={model} size={20} />
      <span className="truncate">{variantName(model, variant)}</span>
    </span>
  );
}

function AssignmentRow({
  role,
  catalog,
  providers,
  module,
  slots,
  suggested,
}: {
  role: RoleBinding;
  catalog: Catalog | undefined;
  providers: Provider[];
  module: Module | undefined;
  /** How many model slots its module has: one needs no slot name. */
  slots: number;
  /** A build the person came here to use. */
  suggested?: string;
}) {
  const manage = useCan('models:manage');
  // Picking a model needs `models:choose`; going back to Automatic does not.
  const choose = useCan('models:choose') && manage;
  const bind = useBindRole();
  const confirm = useConfirm();
  const fitOf = useFit();
  const {plan} = role;
  const {label, icon: Icon} = capability(role.capability);
  const chosen = role.binding?.origin === 'admin' ? role.binding.variant : null;
  const builds = (catalog?.models ?? [])
    .filter(model => model.capability === role.capability)
    .flatMap(model =>
      model.variants
        .filter(variant => variant.id === chosen || variant.downloaded)
        .map(variant => ({model, variant})),
    );
  const find = (id: string | null | undefined) =>
    builds.find(build => build.variant.id === id) ??
    catalog?.models
      .flatMap(model => model.variants.map(variant => ({model, variant})))
      .find(build => build.variant.id === id);
  const running = find(plan.variant);
  const offer =
    suggested && suggested !== chosen
      ? builds.find(build => build.variant.id === suggested)
      : undefined;
  const slotId = role.role.split('.').slice(1).join('.');
  const slot = slotId.replaceAll('.', ' ').replaceAll('_', ' ');
  const reindex = role.capability === 'embed';
  const localOnly = module?.models.find(m => m.slot === slotId)?.local_only;
  // Models elsewhere (cloud chat, a Bloom worker's pictures) never answer
  // a slot that stays local.
  const cloud = localOnly
    ? []
    : providers.flatMap(provider =>
        provider.models
          // One a worker no longer has would only fail: it is shown only
          // while a role is still bound to it.
          .filter(
            model =>
              model.capability === role.capability &&
              (!model.missing || model.variant === chosen),
          )
          .map(model => ({provider, model})),
      );
  const remote = role.binding?.remote ?? null;

  async function change(value: string) {
    const variant = value === AUTOMATIC ? null : value;
    const offered = cloud.find(item => item.model.variant === variant);
    if (
      offered &&
      !(await confirmCloud(confirm, {
        provider: offered.provider.name,
        host: offered.provider.host,
        modules: module ? [module.name] : [],
      }))
    ) {
      return;
    }
    // Vectors from one embedding model mean nothing to another.
    const acknowledge = reindex && role.binding !== null;
    if (
      acknowledge &&
      !(await confirm({
        title: 'Change the embedding model?',
        message:
          'Modules using it must rebuild what they indexed before search works again.',
        confirmLabel: 'Change model',
        destructive: true,
      }))
    ) {
      return;
    }
    bind.mutate({role: role.role, variant, acknowledgeReindex: acknowledge});
  }

  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 py-3.5">
      <Tooltip label={role.role}>
        <span
          tabIndex={0}
          className="flex size-10 shrink-0 items-center justify-center rounded-(--radius-item) bg-muted [&_svg]:size-4"
        >
          {module ? <ModuleIcon name={module.icon} /> : <Icon />}
        </span>
      </Tooltip>
      <div className="min-w-0 flex-1 basis-40">
        <p className="font-medium">{module ? module.name : label}</p>
        {plan.status === 'unsatisfied' ? (
          <p className="text-caption text-destructive">{plan.reason}</p>
        ) : plan.remote ? (
          <LeavesMachine
            provider={plan.remote.provider_name}
            host={plan.remote.host}
          />
        ) : (
          module && (
            <p className="text-caption text-muted-foreground">
              {label}
              {slots > 1 &&
                ` · ${slot.charAt(0).toUpperCase()}${slot.slice(1)}`}
            </p>
          )
        )}
      </div>
      {offer && choose && (
        <Button
          variant="ghost"
          size="sm"
          disabled={bind.isPending}
          onClick={() => void change(offer.variant.id)}
        >
          Use {offer.model.name} here
        </Button>
      )}
      <Select
        value={chosen ?? AUTOMATIC}
        disabled={!manage || (!choose && !chosen) || bind.isPending}
        onValueChange={change}
      >
        <SelectTrigger
          className="w-full min-w-0 rounded-full sm:w-80"
          aria-label={`Model for ${module?.name ?? label}`}
        >
          <SelectValue>
            {remote ? (
              <span className="flex min-w-0 items-center gap-2.5">
                <ModelMark
                  model={{
                    logo: remote.logo,
                    maker: {name: remote.provider_name},
                  }}
                  size={20}
                />
                <span className="truncate">{remote.name}</span>
              </span>
            ) : chosen && running ? (
              <Named model={running.model} variant={running.variant} />
            ) : (
              <span className="flex min-w-0 items-center gap-2.5">
                {running && <ModelMark model={running.model} size={20} />}
                <span className="truncate">
                  {running ? `Automatic · ${running.model.name}` : 'Automatic'}
                </span>
              </span>
            )}
          </SelectValue>
        </SelectTrigger>
        <SelectContent
          align="end"
          className="w-(--radix-select-trigger-width) max-sm:min-w-0 sm:w-md"
        >
          <SelectItem
            value={AUTOMATIC}
            description="Bloom picks the best that fits"
          >
            Automatic
          </SelectItem>
          {builds
            .filter(build => choose || build.variant.id === chosen)
            .map(({model, variant}) => {
              const fit = fitOf(model, variant);
              const FitIcon = fit.icon;
              return (
                <SelectItem
                  key={variant.id}
                  value={variant.id}
                  description={
                    reindex && variant.id !== chosen
                      ? 'Changing this re-indexes your notes.'
                      : undefined
                  }
                  aside={
                    <>
                      {formatBytes(sizeOf(variant))}
                      <FitIcon
                        aria-label={fit.text}
                        className={
                          fit.tone === 'success'
                            ? 'size-3.5 text-success'
                            : 'size-3.5'
                        }
                      />
                    </>
                  }
                >
                  <Named model={model} variant={variant} />
                </SelectItem>
              );
            })}
          {cloud
            .filter(({model}) => choose || model.variant === chosen)
            .map(({provider, model}) => (
              <SelectItem
                key={model.variant}
                value={model.variant}
                aside={
                  <>
                    {provider.name}
                    <CloudIcon
                      aria-label="Runs elsewhere"
                      className="size-3.5"
                    />
                  </>
                }
              >
                <span className="flex min-w-0 items-center gap-2.5">
                  <ModelMark
                    model={{
                      logo: provider.logo,
                      maker: {name: provider.name},
                    }}
                    size={20}
                  />
                  <span className="truncate">{model.name}</span>
                </span>
              </SelectItem>
            ))}
        </SelectContent>
      </Select>
    </li>
  );
}

/** Which model each role uses: the defaults, then each module's slots. */
export function AssignmentsTab() {
  const roles = useRoles();
  const catalog = useCatalog();
  const providers = useProviders().data ?? [];
  const modules = useModules().data ?? [];
  const [params] = useSearchParams();
  const suggested = params.get('variant') ?? undefined;
  return (
    <QueryView query={roles} skeleton={<SkeletonRows count={4} />}>
      {list => {
        const defaults = list.filter(role => role.system);
        const byModule = list.filter(role => !role.system);
        const ownerOf = (role: RoleBinding) =>
          modules.find(module => module.id === role.role.split('.')[0]);
        return list.length === 0 ? (
          <EmptyState
            icon={<WaypointsIcon />}
            title="Nothing to assign yet"
            description="Download a model, or turn on a module that needs one."
          />
        ) : (
          <div className="space-y-8">
            <p className="text-muted-foreground">
              Modules that share a model load it once.
            </p>
            {(
              [
                ['Defaults', defaults],
                ['By module', byModule],
              ] as const
            ).map(
              ([title, group]) =>
                group.length > 0 && (
                  <section key={title}>
                    <SectionLabel>{title}</SectionLabel>
                    <ul className="divide-y border-y">
                      {group.map(role => {
                        const module = role.system ? undefined : ownerOf(role);
                        return (
                          <AssignmentRow
                            key={role.role}
                            role={role}
                            catalog={catalog.data}
                            providers={providers}
                            module={module}
                            slots={module?.models.length ?? 1}
                            suggested={suggested}
                          />
                        );
                      })}
                    </ul>
                  </section>
                ),
            )}
          </div>
        );
      }}
    </QueryView>
  );
}

import {BoxesIcon, ShieldAlertIcon, ShieldCheckIcon} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';
import {toast} from 'sonner';

import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Field,
  Form,
  FormError,
  Input,
  Spinner,
  SubmitButton,
  useAdvanced,
} from '@bloom/ui';
import {ErrorState, SectionLabel} from '@bloom/ui/page';
import {ModelPlanView} from '~/components/model-plan';
import {AccessChanges, AccessList} from '~/components/access';
import {ModuleArt, ModuleTile} from '~/components/module-bits';
import {
  useEnableModule,
  useInstallModule,
  useModule,
  useModulePlan,
} from '~/data/queries';
import type {Module} from '~/data/types';
import {formatBytes} from '~/lib/format';

/** `https://host/repo@v1` → the URL and `v1`; a path or a bare URL as is. */
function parseSource(text: string) {
  const match = text.trim().match(/^(.+)@([^@/:]+)$/);
  return match && !match[1].startsWith('/')
    ? {source: match[1], ref: match[2]}
    : {source: text.trim()};
}

function SourceStep({onInstalled}: {onInstalled: (module: Module) => void}) {
  const install = useInstallModule();

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const source = String(new FormData(event.currentTarget).get('source'));
    install.mutate(parseSource(source), {
      onSuccess: ({module}) => onInstalled(module),
    });
  }

  return (
    <Form onSubmit={submit} className="flex flex-col gap-6">
      <DialogHeader>
        <DialogTitle>Install from Git</DialogTitle>
        <DialogDescription>
          You’ll see what it needs before it’s turned on.
        </DialogDescription>
      </DialogHeader>
      <Field label="Source" hint="Git URL or a path on the server">
        {id => (
          <Input
            id={id}
            name="source"
            placeholder="https://github.com/you/module@v1.0.0"
            className="font-mono text-caption"
            autoComplete="off"
            spellCheck={false}
            required
            autoFocus
          />
        )}
      </Field>
      <p className="flex items-center gap-3 rounded-xl bg-muted px-3.5 py-3 text-caption text-muted-foreground">
        <ShieldAlertIcon className="size-4 shrink-0 text-foreground" />
        Modules run code on this machine. Install only what you trust.
      </p>
      <FormError error={install.error} />
      <DialogFooter>
        <SubmitButton pending={install.isPending}>
          {install.isPending ? 'Fetching the code' : 'Continue'}
        </SubmitButton>
      </DialogFooter>
    </Form>
  );
}

function PlanStep({
  module: initial,
  onClose,
}: {
  module: Module;
  onClose: () => void;
}) {
  // A module just installed is still getting its dependencies: follow it.
  const module = useModule(initial.id).data ?? initial;
  const plan = useModulePlan(module.id);
  const enable = useEnableModule();
  const installing = module.status === 'installing';
  const download = plan.data?.download_bytes ?? 0;
  const ready = Boolean(plan.data?.can_enable) && !installing;

  // The decision has the focus, once there is one to make: Enter turns it
  // on, Escape doesn't.
  const primary = useRef<HTMLButtonElement>(null);
  const focused = useRef(false);
  useEffect(() => {
    if (!ready || focused.current) return;
    focused.current = true;
    primary.current?.focus();
  }, [ready]);

  // Simple says what it downloads and whether it fits; Advanced, which
  // model fills each slot.
  const advanced = useAdvanced();

  function confirm() {
    enable.mutate(module.id, {
      onSuccess: enabled => {
        if (enabled.status === 'blocked') {
          toast.error(enabled.status_reason ?? `${module.name} is blocked`);
        } else if (enabled.status === 'downloading') {
          toast.success(
            `${module.name} is on. It starts once its models are downloaded.`,
          );
        } else {
          toast.success(`${module.name} is on`);
        }
        onClose();
      },
    });
  }

  return (
    <div className="flex flex-col gap-7">
      <ModuleArt
        module={module}
        className="-mx-6 -mt-6 h-28 shrink-0 [mask-image:linear-gradient(#000_50%,transparent)] sm:-mx-8 sm:-mt-8"
      />
      <DialogHeader className="-mt-14 gap-3">
        <ModuleTile
          module={module}
          className="box-content size-12 rounded-xl border-4 border-popover [&>svg]:size-5"
        />
        <div className="space-y-1">
          <DialogTitle>
            Turn on {module.name}{' '}
            <span className="text-sm font-normal text-muted-foreground">
              {module.version}
            </span>
          </DialogTitle>
          <DialogDescription>{module.description}</DialogDescription>
        </div>
      </DialogHeader>

      <section>
        <SectionLabel icon={<ShieldCheckIcon />}>What it can do</SectionLabel>
        <AccessChanges module={module} allow={false} className="mb-4" />
        <AccessList module={module} />
      </section>

      <section>
        <SectionLabel icon={<BoxesIcon />}>Models it will use</SectionLabel>
        {plan.isPending ? (
          <div className="flex items-center gap-3 py-4 text-muted-foreground">
            <Spinner />
            Checking what fits this machine
          </div>
        ) : plan.isError ? (
          <ErrorState error={plan.error} onRetry={() => plan.refetch()} />
        ) : (
          <ModelPlanView plan={plan.data} slots={advanced} />
        )}
        {module.status === 'failed' && (
          <p role="alert" className="mt-3 break-words text-destructive">
            {module.status_reason ??
              'Installing its dependencies failed. Its logs say why.'}
          </p>
        )}
        {plan.data && !plan.data.can_enable && (
          <p role="alert" className="mt-3 text-destructive">
            A model it needs can’t run here, so it stays installed and off.
          </p>
        )}
      </section>

      {/* Stays in view: the decision is always one click away. */}
      <DialogFooter className="sticky -bottom-6 -mx-6 -mb-6 border-t bg-popover px-6 py-4 sm:-mx-8 sm:-mb-8 sm:-bottom-8 sm:px-8 sm:py-5">
        <Button variant="secondary" onClick={onClose}>
          Not now
        </Button>
        <Button
          ref={primary}
          disabled={!ready || enable.isPending}
          onClick={confirm}
        >
          {(enable.isPending || installing) && <Spinner />}
          {installing
            ? 'Installing dependencies'
            : download > 0
              ? `Download ${formatBytes(download)} and turn on`
              : module.access_changes.length
                ? 'Allow and turn on'
                : 'Turn on'}
        </Button>
      </DialogFooter>
    </div>
  );
}

/**
 * Installs a module, then shows its model plan before anything is enabled.
 * Given `module`, it opens straight at the plan: enabling an installed one.
 */
function InstallDialog({
  open,
  onOpenChange,
  module,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  module?: Module;
}) {
  const [installed, setInstalled] = useState<Module>();
  const subject = module ?? installed;

  function change(next: boolean) {
    onOpenChange(next);
    if (!next) setInstalled(undefined);
  }

  return (
    <Dialog open={open} onOpenChange={change}>
      <DialogContent className={subject ? 'max-w-2xl' : 'max-w-lg'}>
        {subject ? (
          <PlanStep
            key={subject.id}
            module={subject}
            onClose={() => change(false)}
          />
        ) : (
          <SourceStep onInstalled={setInstalled} />
        )}
      </DialogContent>
    </Dialog>
  );
}

export {InstallDialog};

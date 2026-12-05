import {ShieldCheckIcon} from 'lucide-react';
import {useState} from 'react';
import {toast} from 'sonner';

import {Field, FormError, Spinner, SubmitButton} from '~/components/form';
import {ModelPlanView} from '~/components/model-plan';
import {describePermission, ModuleTile} from '~/components/module-bits';
import {ErrorState} from '~/components/states';
import {Button} from '~/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '~/components/ui/dialog';
import {Input} from '~/components/ui/input';
import {Skeleton} from '~/components/ui/skeleton';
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
    <form onSubmit={submit} className="flex flex-col gap-6">
      <DialogHeader>
        <DialogTitle>Install a module</DialogTitle>
        <DialogDescription>
          From a git repository or a folder on this machine. Nothing is enabled
          until you have seen what it needs.
        </DialogDescription>
      </DialogHeader>
      <Field
        label="Source"
        hint={
          <>
            A git URL, optionally with <code className="font-mono">@ref</code>,
            or an absolute path on the server such as{' '}
            <code className="font-mono">/srv/modules/notes</code>.
          </>
        }
      >
        {id => (
          <Input
            id={id}
            name="source"
            placeholder="https://github.com/you/module@v1.0.0"
            className="font-mono text-[0.8125rem]"
            autoComplete="off"
            spellCheck={false}
            required
            autoFocus
          />
        )}
      </Field>
      <p className="flex gap-3 rounded-lg bg-muted p-3.5 text-[0.8125rem] text-muted-foreground">
        <ShieldCheckIcon className="mt-0.5 size-4 shrink-0 text-foreground" />A
        module is code that runs on this machine as its own process. That
        isolates it; it does not sandbox it. Install only what you trust.
      </p>
      <FormError error={install.error} />
      <DialogFooter>
        <SubmitButton pending={install.isPending}>
          {install.isPending ? 'Installing' : 'Continue'}
        </SubmitButton>
      </DialogFooter>
      {install.isPending && (
        <p className="-mt-2 text-right text-[0.8125rem] text-muted-foreground motion-enter">
          Fetching the code. This can take a minute.
        </p>
      )}
    </form>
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

  function confirm() {
    enable.mutate(module.id, {
      onSuccess: enabled => {
        if (enabled.status === 'blocked') {
          toast.error(enabled.status_reason ?? `${module.name} is blocked`);
        } else if (enabled.status === 'downloading') {
          toast.success(
            `${module.name} is enabled. It starts once its models are downloaded.`,
          );
        } else {
          toast.success(`${module.name} is enabled`);
        }
        onClose();
      },
    });
  }

  return (
    <div className="flex flex-col gap-7">
      <DialogHeader className="flex-row items-center gap-4">
        <ModuleTile icon={module.icon} className="size-12" />
        <div className="space-y-1">
          <DialogTitle>
            {module.name}{' '}
            <span className="text-sm font-normal text-muted-foreground">
              {module.version}
            </span>
          </DialogTitle>
          <DialogDescription>{module.description}</DialogDescription>
        </div>
      </DialogHeader>

      <section className="space-y-3">
        <h3 className="font-medium">It asks to</h3>
        <ul className="space-y-2.5">
          {module.permissions.map(permission => {
            const {label, detail} = describePermission(permission);
            return (
              <li key={permission} className="flex gap-3">
                <span className="mt-2 size-1.5 shrink-0 rounded-full bg-foreground" />
                <p>
                  <span className="font-medium">{label}.</span>{' '}
                  <span className="text-muted-foreground">{detail}</span>
                </p>
              </li>
            );
          })}
        </ul>
      </section>

      <section className="space-y-3">
        <div className="space-y-1">
          <h3 className="font-medium">Model plan</h3>
          <p className="text-muted-foreground">
            What will run on this machine when you enable it.
          </p>
        </div>
        {plan.isPending ? (
          <div className="flex items-center gap-3 rounded-xl border p-5 text-muted-foreground">
            <Spinner />
            Checking what fits this machine
            <Skeleton className="sr-only" />
          </div>
        ) : plan.isError ? (
          <ErrorState error={plan.error} onRetry={() => plan.refetch()} />
        ) : (
          <ModelPlanView plan={plan.data} />
        )}
        {module.status === 'failed' && (
          <p role="alert" className="text-destructive break-words">
            {module.status_reason ??
              'Installing its dependencies failed. Its logs say why.'}
          </p>
        )}
        {plan.data && !plan.data.can_enable && (
          <p role="alert" className="text-destructive">
            A model this module requires can’t run here, so it can’t be enabled
            yet. It stays installed and disabled.
          </p>
        )}
      </section>

      {/* Stays in view: the decision is always one click away. */}
      <DialogFooter className="sticky -bottom-6 -mx-6 -mb-6 border-t bg-popover px-6 py-4 sm:-mx-8 sm:-mb-8 sm:-bottom-8 sm:px-8 sm:py-5">
        <Button variant="secondary" onClick={onClose}>
          Not now
        </Button>
        <Button
          disabled={!plan.data?.can_enable || installing || enable.isPending}
          onClick={confirm}
        >
          {(enable.isPending || installing) && <Spinner />}
          {installing
            ? 'Installing dependencies'
            : download > 0
              ? `Download ${formatBytes(download)} and enable`
              : 'Enable'}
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

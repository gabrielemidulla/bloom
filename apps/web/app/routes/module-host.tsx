import {useState} from 'react';
import {Link, useParams} from 'react-router';

import {ModuleFrame} from '~/bridge/module-frame';
import {Spinner} from '~/components/form';
import {isEnabled, ModuleTile} from '~/components/module-bits';
import {useCrumbs} from '~/components/shell/crumbs';
import {ErrorState} from '~/components/states';
import {Button} from '~/components/ui/button';
import {useModule} from '~/data/queries';
import type {Module} from '~/data/types';

function Unavailable({module}: {module: Module}) {
  const title =
    module.state === 'failed'
      ? `${module.name} keeps stopping`
      : module.state === 'blocked'
        ? `${module.name} is waiting on a model`
        : `${module.name} is disabled`;
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-6 p-(--space-page) text-center">
      <ModuleTile icon={module.icon} className="size-14 [&>svg]:size-6" />
      <div className="space-y-2">
        <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        <p className="max-w-md text-balance text-muted-foreground">
          {module.reason ?? 'Enable it to use it.'}
        </p>
      </div>
      <Button asChild variant="secondary">
        <Link to={`/modules/${module.id}`} viewTransition>
          Manage module
        </Link>
      </Button>
    </div>
  );
}

export default function ModuleHost() {
  const {id = ''} = useParams();
  const module = useModule(id);
  const [title, setTitle] = useState<{id: string; text: string}>();
  const name = module.data?.name ?? id;
  const pageTitle = title?.id === id ? title.text : undefined;
  useCrumbs(
    ...(pageTitle
      ? [{label: name, to: `/m/${id}`}, {label: pageTitle}]
      : [{label: name}]),
  );

  if (module.isPending) {
    return (
      <div className="flex flex-1 items-center justify-center text-muted-foreground">
        <Spinner className="size-5" />
      </div>
    );
  }
  if (module.isError) {
    return (
      <div className="flex flex-1 items-center justify-center p-(--space-page)">
        <ErrorState
          className="w-full max-w-md border-0"
          error={module.error}
          onRetry={() => module.refetch()}
        />
      </div>
    );
  }
  const usable =
    isEnabled(module.data) &&
    module.data.state !== 'blocked' &&
    module.data.state !== 'failed';
  if (!usable) return <Unavailable module={module.data} />;
  return (
    <ModuleFrame
      key={id}
      moduleId={id}
      onTitle={text => setTitle({id, text})}
    />
  );
}

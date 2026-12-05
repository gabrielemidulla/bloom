import {useState} from 'react';
import {Link, useParams} from 'react-router';

import {ModuleFrame} from '~/bridge/module-frame';
import {Spinner} from '~/components/form';
import {
  isUsable,
  ModuleDownloadProgress,
  ModuleTile,
} from '~/components/module-bits';
import {useCrumbs} from '~/components/shell/crumbs';
import {ErrorState} from '~/components/states';
import {Button} from '~/components/ui/button';
import {useIsAdmin, useModule} from '~/data/queries';
import type {Module} from '~/data/types';

const TITLES: Partial<Record<Module['status'], string>> = {
  failed: 'keeps stopping',
  blocked: 'can’t run yet',
  downloading: 'is downloading its models',
  installing: 'is being installed',
};

function Unavailable({module}: {module: Module}) {
  const admin = useIsAdmin();
  const title = `${module.name} ${TITLES[module.status] ?? 'is disabled'}`;
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-6 p-(--space-page) text-center">
      <ModuleTile icon={module.icon} className="size-14 [&>svg]:size-6" />
      <div className="space-y-2">
        <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        {module.status === 'downloading' ? (
          <ModuleDownloadProgress module={module} className="w-80 max-w-full" />
        ) : (
          <p className="max-w-md text-balance break-words text-muted-foreground">
            {module.status_reason ??
              (admin ? 'Enable it to use it.' : 'An admin can enable it.')}
          </p>
        )}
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
  // A page titled like the module itself adds nothing to the crumbs.
  const pageTitle =
    title?.id === id && title.text !== name ? title.text : undefined;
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
  if (!isUsable(module.data) || !module.data.has_ui) {
    return <Unavailable module={module.data} />;
  }
  return (
    <ModuleFrame
      key={id}
      moduleId={id}
      moduleName={name}
      onTitle={text => setTitle({id, text})}
    />
  );
}

import {SlidersHorizontalIcon} from 'lucide-react';
import {useState} from 'react';
import {Link, Navigate, useLocation, useParams} from 'react-router';

import {Advanced, Button, Spinner, Tooltip} from '@bloom/ui';
import {ErrorState} from '@bloom/ui/page';
import {ModuleFrame} from '~/bridge/module-frame';
import {CHAT} from '~/components/chats';
import {PartOfAdvanced} from '~/components/mode';
import {
  isUsable,
  ModuleArt,
  ModuleDownloadProgress,
  ModuleTile,
} from '~/components/module-bits';
import {useChatStage} from '~/components/shell/chat-stage';
import {TopBarActions, useCrumbs} from '~/components/shell/crumbs';
import {useCan, useModule} from '~/data/queries';
import {NotInstalled} from '~/components/states';
import {ApiError, type Module} from '~/data/types';

const TITLES: Partial<Record<Module['status'], string>> = {
  failed: 'keeps stopping',
  blocked: 'can’t run yet',
  downloading: 'is downloading its models',
  installing: 'is being installed',
};

function Unavailable({module}: {module: Module}) {
  const admin = useCan('modules:manage');
  const title = `${module.name} ${TITLES[module.status] ?? 'is off'}`;
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-6 p-(--space-page) text-center">
      <ModuleArt
        module={module}
        className="flex h-28 w-48 items-center justify-center rounded-2xl"
      >
        <ModuleTile
          module={module}
          className="size-12 rounded-xl bg-background/80 backdrop-blur-sm [&>svg]:size-5"
        />
      </ModuleArt>
      <div className="space-y-2">
        <h2 className="text-xl font-semibold tracking-tight">{title}</h2>
        {module.status === 'downloading' ? (
          <ModuleDownloadProgress module={module} className="w-80 max-w-full" />
        ) : (
          <p className="max-w-md text-balance break-words text-muted-foreground">
            {module.status_reason ??
              (admin ? 'Turn it on to use it.' : 'Ask an admin to turn it on.')}
          </p>
        )}
      </div>
      <Button asChild variant="secondary">
        <Link to={`/modules/${module.id}`} viewTransition>
          {admin ? 'Manage' : 'Details'}
        </Link>
      </Button>
    </div>
  );
}

/** For whoever manages modules: the way from the page to its settings. */
function ManageLink({id}: {id: string}) {
  if (!useCan('modules:manage')) return null;
  return (
    <TopBarActions>
      <Tooltip label="Manage">
        <Button
          asChild
          variant="ghost"
          size="icon-sm"
          className="text-muted-foreground"
        >
          <Link to={`/modules/${id}`} aria-label="Manage" viewTransition>
            <SlidersHorizontalIcon />
          </Link>
        </Button>
      </Tooltip>
    </TopBarActions>
  );
}

/**
 * A chat: the shell shows the chat's page, which outlives this route so
 * Home can hand it the first message. A new chat is Home.
 */
function Chat() {
  const {pathname, search} = useLocation();
  if (!pathname.startsWith(`/m/${CHAT}/c/`)) {
    return <Navigate to={`/${search}`} replace />;
  }
  return null;
}

export default function ModuleHost() {
  const {id = ''} = useParams();
  const module = useModule(id);
  const [title, setTitle] = useState<{id: string; text: string}>();
  const {pathname} = useLocation();
  const name = module.data?.name ?? id;
  const home = `/m/${id}`;
  // A page titled like the module itself adds nothing to the crumbs.
  const pageTitle =
    title?.id === id && title.text !== name ? title.text : undefined;
  const chatTitle = useChatStage()?.title;
  useCrumbs(
    ...(id === CHAT
      ? [{label: chatTitle || 'Chat'}]
      : pageTitle
        ? [{label: name, to: home}, {label: pageTitle}]
        : // On an untitled page of its own, its name still leads back.
          [
            {
              label: name,
              to: pathname.replace(/\/$/, '') === home ? undefined : home,
            },
          ]),
  );

  if (module.isPending) {
    return (
      <div className="flex flex-1 items-center justify-center text-muted-foreground">
        <Spinner className="size-5" />
      </div>
    );
  }
  if (
    module.error instanceof ApiError &&
    module.error.problem.code === 'module_not_found'
  ) {
    return <NotInstalled />;
  }
  if (module.isError) {
    return (
      <div className="flex flex-1 items-center justify-center p-(--space-page)">
        <ErrorState
          className="w-full max-w-md"
          error={module.error}
          onRetry={() => module.refetch()}
        />
      </div>
    );
  }
  if (!isUsable(module.data) || !module.data.has_ui) {
    return <Unavailable module={module.data} />;
  }
  if (id === CHAT) return <Chat />;
  const page = (
    <>
      <ManageLink id={id} />
      <ModuleFrame
        key={id}
        moduleId={id}
        moduleName={name}
        onTitle={text => setTitle({id, text})}
      />
    </>
  );
  return module.data.advanced ? (
    <Advanced fallback={<PartOfAdvanced />}>{page}</Advanced>
  ) : (
    page
  );
}

/**
 * The Lab's first page: the person's workflows, workflows to start from,
 * and the pictures their workflows saved.
 */

import {
  Art,
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  Input,
  StatusDot,
} from '@bloom/ui';
import {Page, PageHeader, PageSection} from '@bloom/ui/page';
import {useBloom} from '@bloom/ui/react';
import {
  CopyIcon,
  EllipsisIcon,
  PencilIcon,
  PlusIcon,
  Trash2Icon,
} from 'lucide-react';
import {useEffect, useState} from 'react';

import {
  createWorkflow,
  deleteGalleryPicture,
  deleteWorkflow,
  duplicateWorkflow,
  type GalleryPicture,
  getWorkflow,
  listGallery,
  listStarters,
  listWorkflows,
  type Starter,
  updateWorkflow,
  type WorkflowIn,
  type WorkflowSummary,
} from './api';
import {Picture} from './picture';
import {say} from './problems';

const WHEN = new Intl.RelativeTimeFormat(undefined, {numeric: 'auto'});
const STEPS: [Intl.RelativeTimeFormatUnit, number][] = [
  ['year', 31_536_000],
  ['month', 2_592_000],
  ['week', 604_800],
  ['day', 86_400],
  ['hour', 3_600],
  ['minute', 60],
];

/** When something happened, as people say it: "2 hours ago". */
function ago(iso: string): string {
  const seconds = (Date.parse(iso) - Date.now()) / 1000;
  for (const [unit, size] of STEPS) {
    if (Math.abs(seconds) >= size) {
      return WHEN.format(Math.round(seconds / size), unit);
    }
  }
  return 'just now';
}

const EMPTY: WorkflowIn = {name: 'Untitled workflow', nodes: {}};

function StarterCard({
  starter,
  onUse,
}: {
  starter: Starter;
  onUse: (starter: Starter) => void;
}) {
  return (
    <button
      type="button"
      onClick={() => onUse(starter)}
      className="group flex flex-col gap-1 rounded-(--radius-card) border bg-card p-5 text-left transition-colors duration-(--duration-fast) hover:bg-accent"
    >
      <span className="font-medium">{starter.workflow.name}</span>
      <span className="text-caption text-muted-foreground">
        {starter.description}
      </span>
    </button>
  );
}

function Rename({
  workflow,
  onClose,
  onRenamed,
}: {
  workflow: WorkflowSummary | null;
  onClose: () => void;
  onRenamed: (name: string) => void;
}) {
  const [name, setName] = useState('');
  useEffect(() => setName(workflow?.name ?? ''), [workflow]);
  return (
    <Dialog open={workflow !== null} onOpenChange={open => !open && onClose()}>
      <DialogContent>
        <form
          className="flex flex-col gap-6"
          onSubmit={event => {
            event.preventDefault();
            if (name.trim()) onRenamed(name.trim());
          }}
        >
          <DialogHeader>
            <DialogTitle>Rename workflow</DialogTitle>
            <DialogDescription className="sr-only">
              A new name for “{workflow?.name}”.
            </DialogDescription>
          </DialogHeader>
          <Input
            aria-label="Name"
            value={name}
            maxLength={200}
            autoFocus
            onChange={event => setName(event.target.value)}
          />
          <DialogFooter>
            <Button variant="secondary" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={!name.trim()}>
              Rename
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function WorkflowRow({
  workflow,
  onOpen,
  onRename,
  onDuplicate,
  onDelete,
}: {
  workflow: WorkflowSummary;
  onOpen: () => void;
  onRename: () => void;
  onDuplicate: () => void;
  onDelete: () => void;
}) {
  return (
    <li className="flex items-center gap-2 rounded-(--radius-item) pr-2 transition-colors duration-(--duration-fast) hover:bg-accent">
      <button
        type="button"
        onClick={onOpen}
        className="flex min-w-0 flex-1 items-center gap-4 py-3 pl-4 text-left"
      >
        <span className="min-w-0 flex-1 truncate font-medium">
          {workflow.name}
        </span>
        {workflow.state === 'running' || workflow.state === 'queued' ? (
          <StatusDot state="progress" label="Running" />
        ) : workflow.state === 'failed' ? (
          <StatusDot state="failed" label="Failed" />
        ) : null}
        <span className="shrink-0 text-caption text-muted-foreground max-sm:hidden">
          {ago(workflow.updated_at)}
        </span>
      </button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`More for “${workflow.name}”`}
          >
            <EllipsisIcon />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={onRename}>
            <PencilIcon />
            Rename
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={onDuplicate}>
            <CopyIcon />
            Duplicate
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem variant="destructive" onSelect={onDelete}>
            <Trash2Icon />
            Delete
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </li>
  );
}

function Gallery({
  pictures,
  onDelete,
}: {
  pictures: GalleryPicture[];
  onDelete: (picture: GalleryPicture) => void;
}) {
  const [open, setOpen] = useState<GalleryPicture | null>(null);
  return (
    <>
      <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
        {pictures.map((each, index) => (
          <li key={each.id}>
            <button
              type="button"
              aria-label={`Open picture ${index + 1}`}
              onClick={() => setOpen(each)}
              className="block aspect-square w-full overflow-hidden rounded-(--radius-item) bg-muted"
            >
              <Picture
                id={each.picture.id}
                alt=""
                className="size-full object-cover"
              />
            </button>
          </li>
        ))}
      </ul>
      <Dialog
        open={open !== null}
        onOpenChange={next => !next && setOpen(null)}
      >
        <DialogContent className="sm:max-w-3xl">
          <DialogHeader>
            <DialogTitle>Saved picture</DialogTitle>
            <DialogDescription>
              {open &&
                `${open.picture.width} × ${open.picture.height}, saved ${ago(open.created_at)}`}
            </DialogDescription>
          </DialogHeader>
          {open && (
            <Picture
              id={open.picture.id}
              alt="The saved picture"
              full
              className="max-h-[60dvh] w-full rounded-(--radius-item)"
            />
          )}
          <DialogFooter>
            <Button
              variant="destructive-ghost"
              onClick={() => {
                if (open) onDelete(open);
                setOpen(null);
              }}
            >
              <Trash2Icon />
              Remove from gallery
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

export function Home() {
  const bloom = useBloom();
  const [workflows, setWorkflows] = useState<WorkflowSummary[]>();
  const [starters, setStarters] = useState<Starter[]>([]);
  const [pictures, setPictures] = useState<GalleryPicture[]>([]);
  const [renaming, setRenaming] = useState<WorkflowSummary | null>(null);

  useEffect(() => {
    bloom.setTitle('');
    listWorkflows().then(setWorkflows, () => {
      setWorkflows([]);
      bloom.toast('Could not load your workflows. Try again.', 'error');
    });
    listStarters().then(setStarters, () => setStarters([]));
    listGallery().then(setPictures, () => setPictures([]));
  }, [bloom]);

  async function create(workflowIn: WorkflowIn) {
    try {
      const made = await createWorkflow({workflowIn});
      bloom.navigate(`/w/${made.id}`);
    } catch (error) {
      bloom.toast(
        say(error, 'Could not make the workflow. Try again.'),
        'error',
      );
    }
  }

  async function rename(workflow: WorkflowSummary, name: string) {
    setRenaming(null);
    try {
      const {nodes, revision} = await getWorkflow({workflow_id: workflow.id});
      await updateWorkflow({
        workflow_id: workflow.id,
        workflowUpdate: {name, nodes, revision},
      });
      setWorkflows(list =>
        list?.map(each => (each.id === workflow.id ? {...each, name} : each)),
      );
    } catch (error) {
      bloom.toast(say(error, 'Could not rename it. Try again.'), 'error');
    }
  }

  async function duplicate(workflow: WorkflowSummary) {
    try {
      const copy = await duplicateWorkflow({workflow_id: workflow.id});
      setWorkflows(list => [{...copy, state: null}, ...(list ?? [])]);
    } catch (error) {
      bloom.toast(say(error, 'Could not duplicate it. Try again.'), 'error');
    }
  }

  async function remove(workflow: WorkflowSummary) {
    const sure = await bloom.confirm({
      title: `Delete “${workflow.name}”?`,
      message: 'The workflow and its runs are deleted for good.',
      confirmLabel: 'Delete',
      destructive: true,
    });
    if (!sure) return;
    try {
      await deleteWorkflow({workflow_id: workflow.id});
      setWorkflows(list => list?.filter(each => each.id !== workflow.id));
    } catch {
      bloom.toast('Could not delete it. Try again.', 'error');
    }
  }

  async function unsave(picture: GalleryPicture) {
    try {
      await deleteGalleryPicture({entry_id: picture.id});
      setPictures(list => list.filter(each => each.id !== picture.id));
    } catch {
      bloom.toast('Could not remove the picture. Try again.', 'error');
    }
  }

  if (!workflows) return null;
  const startFrom = (
    <div className="grid gap-3 sm:grid-cols-2">
      {starters.map(starter => (
        <StarterCard
          key={starter.id}
          starter={starter}
          onUse={each => void create(each.workflow)}
        />
      ))}
    </div>
  );
  return (
    <Page>
      <PageHeader
        title="Lab"
        description="Wire models and small steps into workflows, and run them."
        action={
          <Button onClick={() => void create(EMPTY)}>
            <PlusIcon />
            New workflow
          </Button>
        }
      />
      {workflows.length === 0 ? (
        <section className="mb-(--space-section)">
          <Art
            scene="lab"
            className="flex min-h-56 flex-col justify-end rounded-(--radius-card) p-(--space-card) text-(--on-art) md:min-h-72 md:p-10"
          >
            <h2 className="text-xl font-medium md:text-2xl">
              Start from a workflow
            </h2>
            <p className="mt-2 max-w-md text-balance opacity-80">
              Each is yours to change: open it, look at how it is wired, and run
              it.
            </p>
          </Art>
          <div className="mt-4">{startFrom}</div>
        </section>
      ) : (
        <>
          <PageSection title="Your workflows">
            <ul className="-mx-4 flex flex-col">
              {workflows.map(workflow => (
                <WorkflowRow
                  key={workflow.id}
                  workflow={workflow}
                  onOpen={() => bloom.navigate(`/w/${workflow.id}`)}
                  onRename={() => setRenaming(workflow)}
                  onDuplicate={() => void duplicate(workflow)}
                  onDelete={() => void remove(workflow)}
                />
              ))}
            </ul>
          </PageSection>
          <PageSection title="Start from">{startFrom}</PageSection>
        </>
      )}
      {pictures.length > 0 && (
        <PageSection
          title="Gallery"
          description="Pictures your workflows saved."
        >
          <Gallery pictures={pictures} onDelete={each => void unsave(each)} />
        </PageSection>
      )}
      <Rename
        workflow={renaming}
        onClose={() => setRenaming(null)}
        onRenamed={name => renaming && void rename(renaming, name)}
      />
    </Page>
  );
}

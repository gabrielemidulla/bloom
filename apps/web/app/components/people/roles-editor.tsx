import {
  ArrowLeftIcon,
  ChevronDownIcon,
  CopyIcon,
  LayersIcon,
  LockIcon,
  PlusIcon,
  Trash2Icon,
} from 'lucide-react';
import {useState} from 'react';
import {useSearchParams} from 'react-router';
import {toast} from 'sonner';

import {
  Advanced,
  Avatar,
  Button,
  cn,
  Input,
  Skeleton,
  Spinner,
  Switch,
  Tooltip,
  useConfirm,
} from '@bloom/ui';
import {ErrorState} from '@bloom/ui/page';
import {ModuleIcon} from '~/components/module-icon';
import {
  useCreateUserRole,
  useDeleteUserRole,
  useModules,
  useUpdateUserRole,
  useUserRoles,
  useUsers,
} from '~/data/queries';
import type {
  Module,
  User,
  UserRole,
  UserRoleCreate,
  UserRoleUpdate,
} from '~/data/types';

import {AREAS, PERMISSION_COPY} from './areas';
import {
  changesOf,
  copyName,
  toggleModule,
  togglePermission,
  type RoleDraft,
} from './role-draft';
import {roleError, roleIcon, roleLabel} from './roles';

const NEW = 'new';

function draftOf(role: UserRole): RoleDraft {
  return {
    name: role.name,
    permissions: role.permissions,
    modules: role.modules,
  };
}

function RoleList({
  roles,
  current,
  chosen,
  fresh,
  onSelect,
  onNew,
}: {
  roles: UserRole[];
  current: string;
  /** Whether someone picked it; on a phone the list alone shows none. */
  chosen: boolean;
  fresh: RoleDraft | null;
  onSelect: (id: string) => void;
  onNew: () => void;
}) {
  const item = (selected: boolean) =>
    cn(
      'flex h-11 w-full items-center gap-3 rounded-lg px-3 text-left transition-colors duration-(--duration-fast) ease-out hover:bg-accent [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:stroke-[1.75]',
      selected &&
        (chosen ? 'bg-accent font-medium' : 'md:bg-accent md:font-medium'),
    );
  return (
    <nav aria-label="Roles">
      <ul className="space-y-0.5">
        {roles.map(role => {
          const Icon = roleIcon(role);
          return (
            <li key={role.id}>
              <button
                type="button"
                aria-current={current === role.id ? 'true' : undefined}
                onClick={() => onSelect(role.id)}
                className={item(current === role.id)}
              >
                <Icon aria-hidden className="text-muted-foreground" />
                <span className="min-w-0 flex-1 truncate">
                  {roleLabel(role)}
                </span>
                {role.builtin ? (
                  <LockIcon
                    aria-label="Built-in"
                    className="!size-3.5 text-muted-foreground"
                  />
                ) : (
                  <span className="text-xs font-normal text-muted-foreground tabular-nums">
                    {role.users}
                  </span>
                )}
              </button>
            </li>
          );
        })}
        {fresh && (
          <li>
            <button
              type="button"
              aria-current={current === NEW ? 'true' : undefined}
              onClick={() => onSelect(NEW)}
              className={item(current === NEW)}
            >
              <LayersIcon aria-hidden className="text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate italic">
                {fresh.name || 'New role'}
              </span>
              <span className="size-1.5 rounded-full bg-foreground" />
            </button>
          </li>
        )}
      </ul>
      <Button
        variant="ghost"
        className="mt-2 w-full justify-start px-3 text-muted-foreground"
        onClick={onNew}
      >
        <PlusIcon />
        New role
      </Button>
    </nav>
  );
}

function Members({users}: {users: User[]}) {
  if (!users.length) {
    return <p className="text-[0.8125rem] text-muted-foreground">No one yet</p>;
  }
  const shown = users.slice(0, 5);
  return (
    <div className="flex items-center gap-2">
      <div className="flex -space-x-1">
        {shown.map(user => (
          <Tooltip key={user.id} label={user.name}>
            <span className="flex rounded-full ring-2 ring-background">
              <Avatar name={user.name} className="size-7 text-[0.625rem]" />
            </span>
          </Tooltip>
        ))}
      </div>
      <span className="text-[0.8125rem] text-muted-foreground">
        {users.length === 1 ? '1 person' : `${users.length} people`}
      </span>
    </div>
  );
}

function ToggleRow({
  icon,
  label,
  hint,
  id,
  checked,
  disabled,
  onChange,
}: {
  icon: React.ReactNode;
  label: string;
  hint?: string;
  /** The permission it stands for, as the API names it. */
  id?: string;
  checked: boolean;
  disabled: boolean;
  onChange: (on: boolean) => void;
}) {
  return (
    <label
      className={cn(
        'flex items-center gap-3.5 py-3 [&>svg]:size-4 [&>svg]:shrink-0 [&>svg]:stroke-[1.75] [&>svg]:text-muted-foreground',
        !disabled && 'cursor-pointer',
      )}
    >
      {icon}
      <span className="min-w-0 flex-1">
        <span className="block font-medium">{label}</span>
        {hint && (
          <span className="block text-[0.8125rem] text-muted-foreground">
            {hint}
          </span>
        )}
        {id && (
          <Advanced>
            <code className="block font-mono text-xs text-muted-foreground">
              {id}
            </code>
          </Advanced>
        )}
      </span>
      <Switch
        checked={checked}
        disabled={disabled}
        onCheckedChange={onChange}
      />
    </label>
  );
}

function ModuleAccess({
  draft,
  modules,
  readOnly,
  onChange,
}: {
  draft: RoleDraft;
  modules: Module[];
  readOnly: boolean;
  onChange: (draft: RoleDraft) => void;
}) {
  const every = modules.map(module => module.id);
  const all = draft.modules === '*';
  return (
    <div className="mt-1 rounded-xl bg-muted/50 px-4 py-1">
      <ToggleRow
        icon={<LayersIcon />}
        label="Every module"
        hint="Including ones installed later"
        checked={all}
        disabled={readOnly}
        onChange={on => onChange({...draft, modules: on ? '*' : every})}
      />
      {!all && (
        <ul className="divide-y border-t motion-enter">
          {modules.map(module => (
            <li key={module.id}>
              <ToggleRow
                icon={<ModuleIcon name={module.icon} />}
                label={module.name}
                checked={draft.modules.includes(module.id)}
                disabled={readOnly}
                onChange={on =>
                  onChange(toggleModule(draft, module.id, on, every))
                }
              />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function RoleEditor({
  role,
  saved,
  members,
  roles,
  modules,
  onSelect,
  onDuplicate,
  onDiscardNew,
}: {
  role?: UserRole;
  saved: RoleDraft;
  members: User[];
  roles: UserRole[];
  modules: Module[];
  onSelect: (id: string) => void;
  onDuplicate: (draft: RoleDraft) => void;
  onDiscardNew: () => void;
}) {
  const [draft, setDraft] = useState(saved);
  const create = useCreateUserRole();
  const update = useUpdateUserRole();
  const remove = useDeleteUserRole();
  const confirm = useConfirm();
  const readOnly = role?.builtin ?? false;
  const {count, update: changes} = changesOf(saved, draft);
  const dirty = !role || count > 0;
  const pending = create.isPending || update.isPending;
  const error = roleError(create.error ?? update.error, draft.name.trim());
  const label = role ? roleLabel(role) : draft.name || 'New role';

  function save() {
    if (!draft.name.trim()) {
      toast.error('Give the role a name first.');
      return;
    }
    // Roles only hold permissions from core's catalog.
    if (role) {
      update.mutate(
        {id: role.id, update: changes as UserRoleUpdate},
        {onSuccess: () => toast.success(`${label} saved`)},
      );
    } else {
      create.mutate({...draft, name: draft.name.trim()} as UserRoleCreate, {
        onSuccess: created => {
          toast.success(`${created.name} created`);
          onDiscardNew();
          onSelect(created.id);
        },
      });
    }
  }

  async function onDelete() {
    if (!role) return onDiscardNew();
    const confirmed = await confirm({
      title: `Delete ${label}?`,
      message: 'This can’t be undone.',
      confirmLabel: 'Delete',
      destructive: true,
    });
    if (!confirmed) return;
    remove.mutate(role.id, {
      onSuccess: () => {
        toast.success(`${label} deleted`);
        onSelect('');
      },
      onError: e => toast.error(roleError(e) ?? 'Not deleted'),
    });
  }

  return (
    <div className="min-w-0 pb-24">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-1 basis-60 space-y-3">
          {readOnly ? (
            <h2 className="flex h-11 items-center text-xl font-semibold tracking-tight">
              {label}
            </h2>
          ) : (
            <Input
              aria-label="Role name"
              value={draft.name}
              placeholder="Name the role"
              maxLength={64}
              autoFocus={!role}
              onChange={event => setDraft({...draft, name: event.target.value})}
              className="h-11 max-w-sm text-base font-semibold"
            />
          )}
          {role && <Members users={members} />}
        </div>
        <div className="flex gap-2">
          {role && (
            <Button
              variant="secondary"
              size="sm"
              onClick={() =>
                onDuplicate({
                  ...draft,
                  name: copyName(
                    label,
                    roles.map(r => r.name),
                  ),
                })
              }
            >
              <CopyIcon />
              Duplicate
            </Button>
          )}
          {!readOnly && (
            <Tooltip label="Delete role">
              <Button
                variant="secondary"
                size="icon-sm"
                aria-label="Delete role"
                disabled={remove.isPending}
                onClick={onDelete}
                className="text-destructive"
              >
                {remove.isPending ? <Spinner /> : <Trash2Icon />}
              </Button>
            </Tooltip>
          )}
        </div>
      </div>
      {readOnly && (
        <p className="mt-6 flex items-center gap-2.5 rounded-xl bg-muted px-4 py-3 text-muted-foreground">
          <LockIcon className="size-4 shrink-0" />
          Built-in. Duplicate to change.
        </p>
      )}
      <div className="mt-8 space-y-3">
        {AREAS.map(area => {
          const on = area.permissions.filter(p =>
            draft.permissions.includes(p),
          );
          return (
            <details
              key={area.id}
              open
              className="group rounded-xl border bg-card px-4"
            >
              <summary className="flex h-12 cursor-pointer list-none items-center gap-3 font-medium select-none [&::-webkit-details-marker]:hidden">
                <area.icon aria-hidden className="size-4 stroke-[1.75]" />
                <span className="flex-1">{area.label}</span>
                <span className="text-[0.8125rem] font-normal text-muted-foreground tabular-nums">
                  {on.length} of {area.permissions.length}
                </span>
                <ChevronDownIcon
                  aria-hidden
                  className="size-4 text-muted-foreground transition-transform duration-(--duration-fast) ease-out group-open:rotate-180"
                />
              </summary>
              <div className="divide-y border-t pb-1">
                {area.permissions.map(permission => {
                  const copy = PERMISSION_COPY[permission];
                  return (
                    <ToggleRow
                      key={permission}
                      icon={<copy.icon />}
                      label={copy.label}
                      hint={copy.hint}
                      id={permission}
                      checked={draft.permissions.includes(permission)}
                      disabled={readOnly}
                      onChange={value =>
                        setDraft(togglePermission(draft, permission, value))
                      }
                    />
                  );
                })}
                {area.id === 'modules' && (
                  <div className="py-3">
                    <p className="text-xs font-medium text-muted-foreground">
                      Modules they may open
                    </p>
                    <ModuleAccess
                      draft={draft}
                      modules={modules}
                      readOnly={readOnly}
                      onChange={setDraft}
                    />
                  </div>
                )}
              </div>
            </details>
          );
        })}
      </div>
      {dirty && !readOnly && (
        <div
          role="region"
          aria-label="Unsaved changes"
          className="sticky bottom-4 z-10 mt-8 flex flex-wrap items-center gap-3 rounded-2xl border bg-popover py-2.5 pr-2.5 pl-5 shadow-lg motion-enter"
        >
          <p className="min-w-0 flex-1 basis-40">
            {error ? (
              <span role="alert" className="text-destructive">
                {error}
              </span>
            ) : role ? (
              <span className="font-medium">
                {count === 1 ? '1 change' : `${count} changes`}
              </span>
            ) : (
              <span className="font-medium">New role, not saved yet</span>
            )}
          </p>
          <Button
            variant="ghost"
            onClick={() => {
              create.reset();
              update.reset();
              if (role) setDraft(saved);
              else onDiscardNew();
            }}
          >
            Discard
          </Button>
          <Button disabled={pending} onClick={save}>
            {pending && <Spinner />}
            {role ? 'Save' : 'Create role'}
          </Button>
        </div>
      )}
    </div>
  );
}

/** Roles on the left, the chosen one's permissions on the right. */
export function RolesEditor() {
  const roles = useUserRoles();
  const users = useUsers();
  const modules = useModules();
  const [params, setParams] = useSearchParams();
  const [fresh, setFresh] = useState<RoleDraft | null>(null);
  // Bumped for each new draft, so the editor starts from it afresh.
  const [freshKey, setFreshKey] = useState(0);
  const asked = params.get('role');

  function select(id: string) {
    setParams(
      previous => {
        const next = new URLSearchParams(previous);
        if (id) next.set('role', id);
        else next.delete('role');
        return next;
      },
      {replace: true},
    );
  }

  function startNew(draft: RoleDraft) {
    setFresh(draft);
    setFreshKey(key => key + 1);
    select(NEW);
  }

  if (roles.isError) {
    return <ErrorState error={roles.error} onRetry={() => roles.refetch()} />;
  }
  if (!roles.data) {
    return (
      <div className="grid gap-8 md:grid-cols-[14rem_minmax(0,1fr)]">
        <Skeleton className="h-48 rounded-xl" />
        <Skeleton className="h-96 rounded-xl" />
      </div>
    );
  }
  const list = roles.data;
  const role = list.find(r => r.id === asked);
  const current = asked === NEW && fresh ? NEW : (role ?? list[0]).id;
  const chosen = asked !== null && (role !== undefined || current === NEW);

  return (
    <div className="grid gap-8 md:grid-cols-[14rem_minmax(0,1fr)] md:gap-10">
      <div className={cn(chosen && 'max-md:hidden')}>
        <RoleList
          roles={list}
          current={current}
          chosen={chosen}
          fresh={fresh}
          onSelect={select}
          onNew={() =>
            startNew({
              name: '',
              permissions: ['modules:read', 'modules:use'],
              modules: '*',
            })
          }
        />
      </div>
      <div className={cn(!chosen && 'max-md:hidden')}>
        <Button
          variant="ghost"
          size="sm"
          className="mb-4 -ml-2 text-muted-foreground md:hidden"
          onClick={() => select('')}
        >
          <ArrowLeftIcon />
          Roles
        </Button>
        {current === NEW && fresh ? (
          <RoleEditor
            key={`${NEW}-${freshKey}`}
            saved={fresh}
            members={[]}
            roles={list}
            modules={modules.data ?? []}
            onSelect={select}
            onDuplicate={startNew}
            onDiscardNew={() => {
              setFresh(null);
              select('');
            }}
          />
        ) : (
          <EditorFor
            role={list.find(r => r.id === current) as UserRole}
            users={users.data ?? []}
            roles={list}
            modules={modules.data ?? []}
            onSelect={select}
            onDuplicate={startNew}
          />
        )}
      </div>
    </div>
  );
}

function EditorFor({
  role,
  users,
  roles,
  modules,
  onSelect,
  onDuplicate,
}: {
  role: UserRole;
  users: User[];
  roles: UserRole[];
  modules: Module[];
  onSelect: (id: string) => void;
  onDuplicate: (draft: RoleDraft) => void;
}) {
  const saved = draftOf(role);
  return (
    <RoleEditor
      // A saved change gives the editor a fresh start from what core has.
      key={`${role.id}-${JSON.stringify(saved)}`}
      role={role}
      saved={saved}
      members={users.filter(user => user.role_id === role.id)}
      roles={roles}
      modules={modules}
      onSelect={onSelect}
      onDuplicate={onDuplicate}
      onDiscardNew={() => {}}
    />
  );
}

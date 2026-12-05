import {CrownIcon, ShieldIcon, UserIcon, type LucideIcon} from 'lucide-react';

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@bloom/ui';
import {ApiError, type UserRole} from '~/data/types';

/** `admin` → `Admin`; a custom role keeps the name it was given. */
export function roleLabel(role: Pick<UserRole, 'name' | 'builtin'>): string {
  return role.builtin
    ? role.name.charAt(0).toUpperCase() + role.name.slice(1)
    : role.name;
}

export function roleIcon(role: Pick<UserRole, 'name' | 'builtin'>): LucideIcon {
  if (!role.builtin) return ShieldIcon;
  return role.name === 'admin' ? CrownIcon : UserIcon;
}

/** What went wrong with a role, said for people, by core's problem code. */
export function roleError(error: Error | null, name?: string): string | null {
  if (!error) return null;
  const code = error instanceof ApiError ? error.problem.code : undefined;
  if (code === 'role_name_taken') {
    return `Another role is already called “${name}”. Pick another name.`;
  }
  if (code === 'role_in_use') {
    return 'Someone still has this role, or an invitation gives it. Give them another role first.';
  }
  if (code === 'builtin_role') {
    return 'Built-in roles can’t change. Duplicate it to make your own.';
  }
  if (code === 'last_admin') {
    return 'This is the only admin. Make someone else an admin first.';
  }
  return error.message;
}

export function RoleSelect({
  roles,
  value,
  onChange,
  disabled,
  className,
  label = 'Role',
}: {
  roles: UserRole[];
  value: string;
  onChange: (roleId: string) => void;
  disabled?: boolean;
  className?: string;
  label?: string;
}) {
  return (
    <Select value={value} onValueChange={onChange} disabled={disabled}>
      <SelectTrigger className={className} aria-label={label}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {roles.map(role => {
          const Icon = roleIcon(role);
          return (
            <SelectItem key={role.id} value={role.id}>
              <span className="flex items-center gap-2.5">
                <Icon className="size-4 stroke-[1.75] text-muted-foreground" />
                {roleLabel(role)}
              </span>
            </SelectItem>
          );
        })}
      </SelectContent>
    </Select>
  );
}

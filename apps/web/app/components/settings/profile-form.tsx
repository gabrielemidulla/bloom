import {
  CheckIcon,
  MonitorIcon,
  MoonIcon,
  SlidersHorizontalIcon,
  SparkleIcon,
  SunIcon,
} from 'lucide-react';
import {useEffect, useState} from 'react';
import {toast} from 'sonner';

import {
  Avatar,
  cn,
  Field,
  FormError,
  Input,
  PasswordInput,
  SubmitButton,
  useAdvanced,
} from '@bloom/ui';
import {useSwitchMode} from '~/components/mode';
import {useTheme, type ThemeChoice} from '~/components/theme';
import {useChangePassword, useCurrentUser, useUpdateMe} from '~/data/queries';

// The Theme and Mode pickers: one segmented pill each, 280 px (full width
// on a phone), a segment of it, and the chosen one.
const PILL = 'flex w-full rounded-full bg-muted p-1 sm:w-70';
const SEGMENT =
  'flex h-8 flex-1 items-center justify-center gap-1.5 rounded-full text-[0.8125rem] text-muted-foreground transition-colors duration-(--duration-fast) ease-out hover:text-foreground [&_svg]:size-4';
const SELECTED =
  'bg-primary font-medium text-primary-foreground hover:text-primary-foreground';

const THEMES: Array<{value: ThemeChoice; label: string; icon: typeof SunIcon}> =
  [
    {value: 'light', label: 'Light', icon: SunIcon},
    {value: 'dark', label: 'Dark', icon: MoonIcon},
    {value: 'system', label: 'System', icon: MonitorIcon},
  ];

function ThemePicker() {
  const {theme, setTheme} = useTheme();
  return (
    <div role="radiogroup" aria-label="Theme" className={PILL}>
      {THEMES.map(option => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-checked={theme === option.value}
          onClick={() => setTheme(option.value)}
          className={cn(SEGMENT, theme === option.value && SELECTED)}
        >
          <option.icon aria-hidden />
          {option.label}
        </button>
      ))}
    </div>
  );
}

const MODES = [
  {advanced: false, label: 'Simple', icon: SparkleIcon},
  {advanced: true, label: 'Advanced', icon: SlidersHorizontalIcon},
];

/** Simple or Advanced, saved at once, with a quiet "Saved". */
function ModePicker() {
  const advanced = useAdvanced();
  const {switchTo} = useSwitchMode();
  const [saved, setSaved] = useState(0);
  useEffect(() => {
    if (!saved) return;
    const timer = setTimeout(() => setSaved(0), 1500);
    return () => clearTimeout(timer);
  }, [saved]);
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-4 sm:w-70">
        <h3
          id="mode-label"
          className="text-xs font-medium text-muted-foreground"
        >
          Mode
        </h3>
        {saved > 0 && (
          <span
            key={saved}
            className="flex items-center gap-1 text-xs text-muted-foreground motion-enter"
          >
            <CheckIcon aria-hidden className="size-3.5" />
            Saved
          </span>
        )}
      </div>
      <div role="radiogroup" aria-labelledby="mode-label" className={PILL}>
        {MODES.map(option => (
          <button
            key={option.label}
            type="button"
            role="radio"
            aria-checked={advanced === option.advanced}
            onClick={() =>
              advanced !== option.advanced &&
              switchTo(option.advanced, () => setSaved(Date.now()))
            }
            className={cn(SEGMENT, advanced === option.advanced && SELECTED)}
          >
            <option.icon aria-hidden />
            {option.label}
          </button>
        ))}
      </div>
      <p className="text-[0.8125rem] text-muted-foreground">
        {advanced
          ? 'Choose models, tune parameters, see the details.'
          : 'Bloom picks the models and settings.'}
      </p>
    </div>
  );
}

/**
 * Name, email and password in one form with one Save. The password changes
 * only when a new one is typed.
 */
export function ProfileForm() {
  const user = useCurrentUser();
  const update = useUpdateMe();
  const password = useChangePassword();
  const pending = update.isPending || password.isPending;

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const element = event.currentTarget;
    const data = new FormData(element);
    const name = String(data.get('name')).trim();
    const email = String(data.get('email')).trim();
    const current = String(data.get('current'));
    const next = String(data.get('new'));
    try {
      if (name !== user.name || email !== user.email) {
        await update.mutateAsync({name, email});
      }
      if (next) {
        await password.mutateAsync({
          current_password: current,
          new_password: next,
        });
        element.querySelectorAll('input[type=password]').forEach(input => {
          (input as HTMLInputElement).value = '';
        });
      }
      toast.success(next ? 'Profile and password saved' : 'Profile saved');
    } catch {
      // Shown under the form.
    }
  }

  return (
    <div className="space-y-10">
      <div className="flex items-center gap-4">
        <Avatar name={user.name} className="size-14 text-lg" />
        <div className="min-w-0">
          <p className="truncate text-base font-semibold">{user.name}</p>
          <p className="truncate text-muted-foreground">
            <span className="capitalize">{user.role}</span> · {user.email}
          </p>
        </div>
      </div>
      <form onSubmit={save} className="flex flex-col gap-6">
        <div className="grid gap-6 sm:grid-cols-2">
          <Field label="Name">
            {id => (
              <Input
                id={id}
                name="name"
                autoComplete="name"
                defaultValue={user.name}
                required
              />
            )}
          </Field>
          <Field label="Email">
            {id => (
              <Input
                id={id}
                name="email"
                type="email"
                autoComplete="username"
                defaultValue={user.email}
                required
              />
            )}
          </Field>
        </div>
        <hr />
        <div className="grid gap-6 sm:grid-cols-2">
          <Field label="Current password">
            {id => (
              <PasswordInput
                id={id}
                name="current"
                autoComplete="current-password"
              />
            )}
          </Field>
          <Field
            label="New password"
            hint="At least 8 characters. Signs out your other browsers."
          >
            {id => (
              <PasswordInput
                id={id}
                name="new"
                autoComplete="new-password"
                minLength={8}
              />
            )}
          </Field>
        </div>
        <FormError error={password.error} />
        <SubmitButton pending={pending} className="self-start">
          Save
        </SubmitButton>
      </form>
      <hr />
      <div className="space-y-3">
        <h3 className="text-xs font-medium text-muted-foreground">Theme</h3>
        <ThemePicker />
      </div>
      <ModePicker />
    </div>
  );
}

import {useState} from 'react';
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
  PasswordInput,
  Segmented,
  Spinner,
} from '@bloom/ui';
import {useLibrarySettings, useUpdateLibrarySettings} from '~/data/queries';
import type {LibrarySettings, LibrarySettingsIn} from '~/data/types';

type Level = NonNullable<LibrarySettings['max_level']>;
type Key = 'civitai_key' | 'hf_token';

const LEVELS: Array<{value: Level; label: string}> = [
  {value: 'pg13', label: 'PG-13'},
  {value: 'r', label: 'R'},
  {value: 'x', label: 'X'},
];

const KEYS: Array<{key: Key; label: string; hint: string}> = [
  {
    key: 'civitai_key',
    label: 'Civitai API key',
    hint: 'For files Civitai only gives to people signed in.',
  },
  {
    key: 'hf_token',
    label: 'Hugging Face token',
    hint: 'A read token, for gated files whose licence you accepted.',
  },
];

/** A key's field: whether one is set, a new one, or none at all. */
function KeyField({
  label,
  hint,
  set,
  name,
  onRemove,
  removing,
}: {
  label: string;
  hint: string;
  set: boolean;
  name: Key;
  onRemove: () => void;
  removing: boolean;
}) {
  return (
    <Field
      label={label}
      hint={
        <span className="flex items-center justify-between gap-3">
          <span>
            {set ? 'Set. ' : 'Not set. '}
            {hint}
          </span>
          {set && (
            <Button
              variant="destructive-ghost"
              size="sm"
              className="-my-1.5 -mr-3.5"
              disabled={removing}
              onClick={onRemove}
            >
              Remove
            </Button>
          )}
        </span>
      }
    >
      {id => (
        <PasswordInput
          id={id}
          name={name}
          autoComplete="off"
          placeholder={set ? 'Paste a new one to replace it' : undefined}
        />
      )}
    </Field>
  );
}

function SettingsForm({
  settings,
  onDone,
}: {
  settings: LibrarySettings;
  onDone: () => void;
}) {
  const update = useUpdateLibrarySettings();
  const [level, setLevel] = useState<Level>(settings.max_level ?? 'pg13');

  function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const change: LibrarySettingsIn = {max_level: level};
    for (const {key} of KEYS) {
      const given = String(form.get(key) ?? '').trim();
      // Left empty, a key stays as it is: Remove is how it goes.
      if (given) change[key] = given;
    }
    void settle(change, 'Library settings saved').then(saved => {
      if (saved) onDone();
    });
  }

  // Awaited, not a callback: the saved settings remount this form.
  async function settle(change: LibrarySettingsIn, said: string) {
    try {
      await update.mutateAsync(change);
    } catch {
      return false; // Shown by FormError.
    }
    toast.success(said);
    return true;
  }

  function remove(key: Key, label: string) {
    void settle({[key]: ''}, `${label} removed`);
  }

  return (
    <Form onSubmit={save} className="flex flex-col gap-6">
      <DialogHeader>
        <DialogTitle>Library settings</DialogTitle>
        <DialogDescription>
          What Find lists and adds, for everyone on this Bloom.
        </DialogDescription>
      </DialogHeader>
      <div className="flex flex-col gap-2">
        <span id="library-level" className="text-sm font-medium">
          Most mature content
        </span>
        <Segmented
          aria-labelledby="library-level"
          options={LEVELS}
          value={level}
          onChange={setLevel}
          className="sm:w-full"
        />
        <p className="text-caption text-muted-foreground">
          Anything rated above this is never listed or added. Pictures above PG
          come blurred.
        </p>
      </div>
      {KEYS.map(({key, label, hint}) => (
        <KeyField
          key={key}
          name={key}
          label={label}
          hint={hint}
          set={settings[key]}
          removing={update.isPending}
          onRemove={() => remove(key, label)}
        />
      ))}
      <p className="-mt-2 text-caption text-muted-foreground">
        Keys are stored encrypted. Bloom never shows them again.
      </p>
      <FormError error={update.error} />
      <DialogFooter>
        <Button type="submit" disabled={update.isPending}>
          {update.isPending && <Spinner />}
          Save
        </Button>
      </DialogFooter>
    </Form>
  );
}

/** The library's ceiling and keys, for those who manage models. */
export function LoraSettings({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const settings = useLibrarySettings();
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        {settings.data ? (
          <SettingsForm
            // A save that lands while open starts the form from it again.
            key={JSON.stringify(settings.data)}
            settings={settings.data}
            onDone={() => onOpenChange(false)}
          />
        ) : (
          <DialogHeader>
            <DialogTitle>Library settings</DialogTitle>
            <DialogDescription>
              {settings.error?.message ?? 'Loading…'}
            </DialogDescription>
          </DialogHeader>
        )}
      </DialogContent>
    </Dialog>
  );
}

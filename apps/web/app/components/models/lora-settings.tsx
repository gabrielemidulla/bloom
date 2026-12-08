import {useState} from 'react';
import {toast} from 'sonner';

import {
  BrandLogo,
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
  Switch,
} from '@bloom/ui';
import {KEY_PAGES} from '~/components/models/lora-sheet';
import {useLibrarySettings, useUpdateLibrarySettings} from '~/data/queries';
import type {LibrarySettings, LibrarySettingsIn} from '~/data/types';

type Level = NonNullable<LibrarySettings['max_level']>;
type Key = 'civitai_key' | 'hf_token';

const LEVELS: Array<{value: Level; label: string}> = [
  {value: 'pg13', label: 'PG-13'},
  {value: 'r', label: 'R'},
  {value: 'x', label: 'X'},
  {value: 'xxx', label: 'XXX'},
];

const KEYS: Array<{
  key: Key;
  source: keyof typeof KEY_PAGES;
  label: string;
  hint: string;
}> = [
  {
    key: 'civitai_key',
    source: 'civitai',
    label: 'Civitai API key',
    hint: 'For files whose creator lets only people signed in download them.',
  },
  {
    key: 'hf_token',
    source: 'hf',
    label: 'Hugging Face token',
    hint: 'For gated files whose licence you accepted on Hugging Face.',
  },
];

/** A key's field: whether one is set, a new one, or none at all. */
function KeyField({
  label,
  hint,
  source,
  set,
  name,
  onRemove,
  removing,
}: {
  label: string;
  hint: string;
  source: keyof typeof KEY_PAGES;
  set: boolean;
  name: Key;
  onRemove: () => void;
  removing: boolean;
}) {
  const page = KEY_PAGES[source];
  return (
    <div className="flex items-start gap-3">
      <BrandLogo
        name={source === 'hf' ? 'huggingface' : 'civitai'}
        className="mt-7"
      />
      <Field
        label={label}
        className="min-w-0 flex-1"
        hint={
          <span className="flex items-start justify-between gap-3">
            <span>
              {set ? 'Set. ' : 'Not set. '}
              {hint} Make one in{' '}
              <a
                href={page.url}
                target="_blank"
                rel="noreferrer"
                className="text-foreground underline underline-offset-4"
              >
                {page.where}
              </a>
              .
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
    </div>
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
  const [people, setPeople] = useState(settings.allow_real_people ?? false);

  function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const change: LibrarySettingsIn = {
      max_level: level,
      allow_real_people: people,
    };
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
          What Find lists and adds, for everyone on this Bloom. As the admin,
          you are responsible for what you add.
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
          Find hides anything rated above this, and Bloom won’t add it. Civitai
          content not rated yet counts as R. Pictures rated above PG come
          blurred until someone clicks them, and so do all of Hugging Face’s,
          which are not rated.
        </p>
      </div>
      <div className="flex items-start justify-between gap-4">
        <div className="space-y-1">
          <label htmlFor="library-people" className="block text-sm font-medium">
            Allow models of real people
          </label>
          <p
            id="library-people-hint"
            className="text-caption text-muted-foreground"
          >
            While off, Bloom refuses LoRAs made to draw a real person. This
            works on Civitai, which marks them. Hugging Face marks nothing, so
            check a LoRA’s page there before adding it.
          </p>
        </div>
        <Switch
          id="library-people"
          aria-describedby="library-people-hint"
          checked={people}
          onCheckedChange={setPeople}
        />
      </div>
      {KEYS.map(({key, source, label, hint}) => (
        <KeyField
          key={key}
          name={key}
          source={source}
          label={label}
          hint={hint}
          set={settings[key]}
          removing={update.isPending}
          onRemove={() => remove(key, label)}
        />
      ))}
      <p className="-mt-2 text-caption text-muted-foreground">
        Find works without keys. Keys are stored encrypted, sent only to the
        site they are for, and never shown again.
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

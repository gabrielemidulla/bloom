import {ArrowUpRightIcon, InfoIcon} from 'lucide-react';
import {useId, useState} from 'react';
import {toast} from 'sonner';

import {
  Badge,
  BrandLogo,
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Form,
  FormError,
  Label,
  PasswordInput,
  Popover,
  PopoverContent,
  PopoverTrigger,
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
  get: string;
  hint: string;
}> = [
  {
    key: 'civitai_key',
    source: 'civitai',
    label: 'Civitai API key',
    get: 'Get a key',
    hint: 'For files Civitai gives only to people signed in.',
  },
  {
    key: 'hf_token',
    source: 'hf',
    label: 'Hugging Face token',
    get: 'Get a token',
    hint: 'For gated files whose licence you accepted.',
  },
];

/**
 * An "i" beside a label that opens its explanation. A popover, not a
 * tooltip: a phone has no hover, and the text is read, not glanced at.
 */
function InfoHint({about, children}: {about: string; children: string}) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={`About ${about}`}
          className="size-6 text-muted-foreground hover:text-foreground data-[state=open]:bg-accent data-[state=open]:text-foreground"
        >
          <InfoIcon className="size-3.5" />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        side="top"
        align="start"
        aria-label={`About ${about}`}
        className="w-72 px-3.5 py-3 text-caption"
      >
        {children}
      </PopoverContent>
    </Popover>
  );
}

/** A key: whether one is set, where to get one, and a field for a new one. */
function KeyField({
  label,
  get,
  hint,
  source,
  set,
  name,
  onRemove,
  removing,
}: {
  label: string;
  /** The link to the source's page that makes one. */
  get: string;
  hint: string;
  source: keyof typeof KEY_PAGES;
  set: boolean;
  name: Key;
  onRemove: () => void;
  removing: boolean;
}) {
  const id = useId();
  const page = KEY_PAGES[source];
  return (
    // On a phone the link moves under the field: beside the label and its
    // state it would wrap onto a line of its own.
    <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-2">
      <div className="flex min-w-0 items-center gap-1.5">
        <BrandLogo
          name={source === 'hf' ? 'huggingface' : 'civitai'}
          size={20}
          className="mr-0.5"
        />
        <Label htmlFor={id}>{label}</Label>
        <InfoHint about={`the ${label}`}>
          {`${hint} Make one in ${page.where}.`}
        </InfoHint>
        <Badge variant={set ? 'secondary' : 'outline'}>
          {set ? 'Set' : 'Not set'}
        </Badge>
      </div>
      <a
        href={page.url}
        target="_blank"
        rel="noreferrer"
        className="col-span-2 row-start-3 inline-flex items-center gap-1 justify-self-start text-caption text-muted-foreground underline-offset-4 transition-colors hover:text-foreground hover:underline sm:col-span-1 sm:col-start-2 sm:row-start-1 sm:justify-self-end"
      >
        {get}
        <ArrowUpRightIcon aria-hidden className="size-3.5" />
      </a>
      <div className="col-span-2 row-start-2 flex items-center gap-2">
        <div className="min-w-0 flex-1">
          <PasswordInput
            id={id}
            name={name}
            autoComplete="off"
            placeholder={set ? 'Paste one to replace it' : undefined}
          />
        </div>
        {set && (
          <Button
            variant="destructive-ghost"
            size="sm"
            className="-mr-3.5"
            aria-label={`Remove the ${label}`}
            disabled={removing}
            onClick={onRemove}
          >
            Remove
          </Button>
        )}
      </div>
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
        <DialogDescription>For everyone on this Bloom.</DialogDescription>
      </DialogHeader>
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-1.5">
          <span id="library-level" className="text-sm font-medium">
            Most mature content
          </span>
          <InfoHint about="most mature content">
            Find hides anything rated above this, and Bloom won’t add it.
            Civitai counts what it hasn’t rated as R. Pictures above PG stay
            blurred until clicked, and so do all of Hugging Face’s, which has no
            ratings. You are responsible for what you add.
          </InfoHint>
        </div>
        <Segmented
          aria-labelledby="library-level"
          options={LEVELS}
          value={level}
          onChange={setLevel}
          className="sm:w-56"
        />
      </div>
      <div className="flex items-center justify-between gap-4">
        <div className="flex items-center gap-1.5">
          <label htmlFor="library-people" className="text-sm font-medium">
            Allow models of real people
          </label>
          <InfoHint about="models of real people">
            While off, Bloom refuses LoRAs and checkpoints made to draw a real
            person. Civitai marks them; Hugging Face doesn’t, so check a LoRA’s
            page there before adding it.
          </InfoHint>
        </div>
        <Switch
          id="library-people"
          checked={people}
          onCheckedChange={setPeople}
        />
      </div>
      <section
        aria-labelledby="library-keys"
        className="flex flex-col gap-5 border-t pt-6"
      >
        <div className="flex items-center gap-1.5">
          <h3
            id="library-keys"
            className="text-caption font-medium text-muted-foreground"
          >
            Keys
          </h3>
          <InfoHint about="keys">
            Find works without them. They are stored encrypted, sent only to
            their own site, and never shown again.
          </InfoHint>
        </div>
        {KEYS.map(({key, source, label, get, hint}) => (
          <KeyField
            key={key}
            name={key}
            source={source}
            label={label}
            get={get}
            hint={hint}
            set={settings[key]}
            removing={update.isPending}
            onRemove={() => remove(key, label)}
          />
        ))}
      </section>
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

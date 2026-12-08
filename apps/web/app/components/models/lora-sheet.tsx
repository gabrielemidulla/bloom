import {
  ArrowUpRightIcon,
  CheckIcon,
  CircleAlertIcon,
  CircleSlashIcon,
  CopyIcon,
  EyeOffIcon,
  KeyRoundIcon,
  PlusIcon,
  RotateCwIcon,
} from 'lucide-react';
import {useState} from 'react';

import {
  Advanced,
  Art,
  Badge,
  BrandLogo,
  Button,
  cn,
  DialogDescription,
  DialogTitle,
  FormError,
  Progress,
  Skeleton,
  Spinner,
  Switch,
} from '@bloom/ui';
import {copyText, SidePanel} from '~/components/settings/parts';
import {
  libraryThumbnail,
  useAddLora,
  useCan,
  useLibraryImports,
  useLibraryOffer,
} from '~/data/queries';
import type {LibraryCard, LibraryImport, LibraryOffer} from '~/data/types';
import {formatBytes, formatCount, formatDate} from '~/lib/format';

export const SOURCES = {civitai: 'Civitai', hf: 'Hugging Face'} as const;

// Pictures someone chose to see, by thumbnail id: until the page reloads,
// a picture shown on its card is shown in its sheet too.
const revealed = new Set<string>();

/**
 * A LoRA's picture as the source shows it, blurred when the model manager
 * blurred it until someone clicks it; its own cover when there is none, or
 * it does not load.
 */
export function LoraPicture({
  card,
  className,
}: {
  card: Pick<LibraryCard, 'id' | 'name' | 'thumbnail' | 'blurred'>;
  className?: string;
}) {
  const [broken, setBroken] = useState(false);
  const [shown, setShown] = useState(
    () => !!card.thumbnail && revealed.has(card.thumbnail),
  );
  const picture = card.thumbnail && !broken ? card.thumbnail : null;
  const blurred = !!card.blurred && !shown;
  const reveal = blurred && picture !== null;
  return (
    <div
      className={cn(
        'relative overflow-hidden bg-muted',
        // Above a card's own button, which covers the whole card: blurred,
        // a click on the picture shows it rather than opening the card.
        reveal && 'z-10',
        className,
      )}
    >
      {picture ? (
        <img
          src={libraryThumbnail(picture, !!card.blurred && shown)}
          alt=""
          loading="lazy"
          onError={() => setBroken(true)}
          className="size-full object-cover"
        />
      ) : (
        <Art seed={card.id} className="size-full" />
      )}
      {blurred && picture ? (
        <button
          type="button"
          aria-label={`Show the picture of ${card.name}`}
          onClick={() => {
            revealed.add(picture);
            setShown(true);
          }}
          className="group/reveal absolute inset-0 z-10 flex items-end p-2.5 focus-visible:outline-none"
        >
          <Badge
            variant="secondary"
            className="bg-background/80 text-muted-foreground backdrop-blur-sm transition-colors duration-(--duration-fast) ease-out group-hover/reveal:text-foreground group-focus-visible/reveal:outline-2 group-focus-visible/reveal:outline-ring"
          >
            <EyeOffIcon />
            Blurred · Show
          </Badge>
        </button>
      ) : (
        blurred && (
          <Badge
            variant="secondary"
            className="absolute bottom-2.5 left-2.5 bg-background/80 text-muted-foreground backdrop-blur-sm"
          >
            <EyeOffIcon />
            Blurred
          </Badge>
        )
      )}
    </div>
  );
}

/** The words that call a LoRA up, as quiet mono pills. */
export function TriggerWords({
  words = [],
  limit,
  className,
}: {
  words?: string[];
  limit?: number;
  className?: string;
}) {
  if (!words.length) return null;
  const shown = limit ? words.slice(0, limit) : words;
  const more = words.length - shown.length;
  return (
    <p className={cn('flex min-w-0 flex-wrap gap-1', className)}>
      {shown.map(word => (
        <span
          key={word}
          className="max-w-full truncate rounded-full bg-muted px-2 py-0.5 font-mono text-xs text-muted-foreground"
        >
          {word}
        </span>
      ))}
      {more > 0 && (
        <span className="px-1 py-0.5 text-xs text-muted-foreground">
          +{more}
        </span>
      )}
    </p>
  );
}

/** The newest import of a version, if it was ever started. */
export const importOf = (
  imports: LibraryImport[] | undefined,
  card: Pick<LibraryCard, 'source' | 'id'>,
) =>
  imports?.find(
    found => found.source === card.source && found.version === card.id,
  );

/** How far an import is, in words and as 0–1. */
export function importProgress(found: LibraryImport) {
  if (found.stage === 'checking') {
    return {value: 1, words: 'Checking the file is safe to use'};
  }
  const value = found.bytes_total ? found.bytes_done! / found.bytes_total : 0;
  return {
    value,
    words: `Downloading · ${Math.round(value * 100)}% of ${formatBytes(found.bytes_total)}`,
  };
}

const PICTURE = 'aspect-[16/10] w-full rounded-(--radius-card)';

function Fact({label, children}: {label: string; children: React.ReactNode}) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-2.5">
      <dt className="shrink-0 text-muted-foreground">{label}</dt>
      <dd className="min-w-0 text-right break-words">{children}</dd>
    </div>
  );
}

/** Where each source makes the key Bloom asks for. */
export const KEY_PAGES = {
  civitai: {
    url: 'https://civitai.com/user/account',
    where: 'Civitai › Account settings › API keys',
  },
  hf: {
    url: 'https://huggingface.co/settings/tokens',
    where: 'Hugging Face › Settings › Access tokens, a Read token',
  },
} as const;

/**
 * A file the source gives only with a key: what to do, for an admin the
 * way to the key field and to where the key is made.
 */
function KeyNeeded({
  offer,
  onSettings,
}: {
  offer: LibraryOffer;
  onSettings: () => void;
}) {
  const manage = useCan('models:manage');
  const source = SOURCES[offer.source];
  const page = KEY_PAGES[offer.source];
  return (
    <div className="space-y-3 motion-enter">
      <div className="flex gap-3 rounded-(--radius-item) bg-muted px-4 py-3">
        <KeyRoundIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0 break-words">
          <p className="font-medium">A {source} key is needed</p>
          <p className="text-caption text-muted-foreground">
            {offer.refusal!.detail}
          </p>
        </div>
      </div>
      {manage ? (
        <div className="flex flex-col gap-2 sm:flex-row">
          <Button className="sm:flex-1" onClick={onSettings}>
            <KeyRoundIcon />
            Add a key
          </Button>
          <Button variant="secondary" className="sm:flex-1" asChild>
            <a href={page.url} target="_blank" rel="noreferrer">
              Make one on {source}
              <ArrowUpRightIcon />
            </a>
          </Button>
        </div>
      ) : (
        <p className="text-caption text-muted-foreground">
          Ask an admin to add a {source} key to Bloom.
        </p>
      )}
    </div>
  );
}

/**
 * For an SDXL checkpoint, in Advanced: draw with the VAE baked into its
 * file rather than the shared one that does not overflow in half
 * precision, as some checkpoints' own VAEs are tuned for their look.
 */
function OwnVae({
  checked,
  onChange,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="flex items-start justify-between gap-4 text-caption">
      <span className="min-w-0">
        <span className="block font-medium text-foreground">
          Use the checkpoint’s own VAE
        </span>
        <span className="block text-muted-foreground">
          Bloom draws SDXL with a shared VAE that stays sharp in half precision.
          Some checkpoints tune their own.
        </span>
      </span>
      <Switch checked={checked} onCheckedChange={onChange} />
    </label>
  );
}

/** Where the person stands with this file, and the one thing to do. */
function Action({
  offer,
  found,
  onSettings,
}: {
  offer: LibraryOffer;
  found?: LibraryImport;
  onSettings: () => void;
}) {
  const manage = useCan('models:manage');
  const add = useAddLora();
  const [ownVae, setOwnVae] = useState(false);
  const source = SOURCES[offer.source];
  const sdxlCheckpoint = offer.kind === 'checkpoint' && offer.family === 'sdxl';
  const start = () =>
    add.mutate({
      source: offer.source,
      id: offer.id,
      ...(sdxlCheckpoint && ownVae ? {own_vae: true} : {}),
    });

  if (found?.status === 'running') {
    const {value, words} = importProgress(found);
    return (
      <div className="space-y-2.5 motion-enter" aria-live="polite">
        <p className="flex items-center gap-2 font-medium">
          <Spinner />
          Adding {offer.name}
        </p>
        <Progress value={value} label={`Adding ${offer.name}`} />
        <p className="text-caption text-muted-foreground">{words}</p>
      </div>
    );
  }
  if (offer.added) {
    return (
      <p
        className="flex items-center gap-2 font-medium motion-enter"
        aria-live="polite"
      >
        <CheckIcon className="size-4 text-success" />
        In your library
      </p>
    );
  }
  if (offer.refusal?.code === 'key_required') {
    return <KeyNeeded offer={offer} onSettings={onSettings} />;
  }
  if (offer.refusal) {
    return (
      <div className="flex gap-3 rounded-(--radius-item) bg-muted px-4 py-3 motion-enter">
        <CircleSlashIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0 break-words">
          <p className="font-medium">Bloom can’t add this</p>
          <p className="text-caption text-muted-foreground">
            {offer.refusal.detail}
          </p>
        </div>
      </div>
    );
  }
  if (!manage) {
    return (
      <div className="space-y-3">
        <p className="text-muted-foreground">Ask an admin to add this.</p>
        <Button variant="secondary" className="w-full" asChild>
          <a href={offer.url} target="_blank" rel="noreferrer">
            Open on {source}
            <ArrowUpRightIcon />
          </a>
        </Button>
      </div>
    );
  }
  const failed = found?.status === 'failed' && found.error;
  return (
    <div className="space-y-3">
      {failed && (
        <div
          role="alert"
          className="flex gap-3 rounded-(--radius-item) bg-destructive/10 px-4 py-3 text-destructive motion-enter"
        >
          <CircleAlertIcon className="mt-0.5 size-4 shrink-0" />
          <div className="min-w-0 break-words">
            <p className="font-medium">It wasn’t added</p>
            <p className="text-caption opacity-90">{found.error!.detail}</p>
          </div>
        </div>
      )}
      {sdxlCheckpoint && (
        <Advanced>
          <OwnVae checked={ownVae} onChange={setOwnVae} />
        </Advanced>
      )}
      <FormError error={add.error} />
      <Button className="w-full" disabled={add.isPending} onClick={start}>
        {add.isPending ? <Spinner /> : failed ? <RotateCwIcon /> : <PlusIcon />}
        {failed ? 'Try again' : 'Add'}
      </Button>
    </div>
  );
}

function CopyWord({word}: {word: string}) {
  return (
    <button
      type="button"
      onClick={() => void copyText(word, 'Trigger word')}
      aria-label={`Copy ${word}`}
      className="hit-area inline-flex max-w-full items-center gap-1.5 rounded-full bg-muted px-3 py-1 font-mono text-xs transition-colors duration-(--duration-fast) ease-out hover:bg-accent [&_svg]:size-3 [&_svg]:shrink-0 [&_svg]:text-muted-foreground"
    >
      <span className="truncate">{word}</span>
      <CopyIcon />
    </button>
  );
}

function OfferBody({
  offer,
  found,
  onSettings,
}: {
  offer: LibraryOffer;
  found?: LibraryImport;
  onSettings: () => void;
}) {
  const source = SOURCES[offer.source];
  const after = offer.disk_free_after_bytes;
  const words = offer.trained_words ?? [];
  const license = offer.license ?? {};
  const terms = license.terms ?? [];
  const base = license.base ?? [];
  const image = offer.image;
  const vae = offer.vae_bytes ?? 0;
  return (
    <>
      <div className="flex flex-col gap-7 p-6 pb-8">
        {/* The title first: the panel's close button sits beside it. */}
        <div className="min-w-0 space-y-1 pr-8">
          <DialogTitle className="text-lg font-semibold tracking-tight break-words">
            {offer.name}
          </DialogTitle>
          <DialogDescription>
            {offer.creator ? `By ${offer.creator} on ${source}` : source}
          </DialogDescription>
        </div>
        <LoraPicture card={offer} className={PICTURE} />
        {offer.unchecked && (
          <p className="text-caption text-muted-foreground">
            {offer.unchecked}
          </p>
        )}
        {words.length > 0 && (
          <section className="space-y-2">
            <h3 className="text-xs font-medium text-muted-foreground">
              Trigger words · put them in a prompt
            </h3>
            <p className="flex flex-wrap gap-1.5">
              {words.map(word => (
                <CopyWord key={word} word={word} />
              ))}
            </p>
          </section>
        )}
        <dl className="divide-y border-y text-caption">
          <Fact label="Family">{offer.family_name ?? 'Unknown'}</Fact>
          {offer.trained_on && (
            <Fact label="Trained on">{offer.trained_on}</Fact>
          )}
          {image && (
            <Fact label="Draws">
              {image.size} px
              <Advanced>
                <span className="text-muted-foreground">
                  {' '}
                  · {image.steps} steps · CFG {image.cfg_scale}
                </span>
              </Advanced>
            </Fact>
          )}
          {offer.bytes !== null && offer.bytes !== undefined && (
            <Fact label="Disk">
              Uses {formatBytes(offer.bytes + vae)}
              {vae > 0 && (
                <span className="text-muted-foreground">
                  {' '}
                  with its {formatBytes(vae)} VAE
                </span>
              )}
              {after !== null && after !== undefined && (
                <span className="text-muted-foreground">
                  {' '}
                  · {formatBytes(Math.max(0, after))} stays free
                </span>
              )}
            </Fact>
          )}
          {typeof offer.downloads === 'number' && (
            <Fact
              label={
                offer.source === 'hf' ? 'Downloads last month' : 'Downloads'
              }
            >
              <span className="tabular-nums">
                {formatCount(offer.downloads, true)}
              </span>
            </Fact>
          )}
          {typeof offer.likes === 'number' && (
            <Fact label="Likes">
              <span className="tabular-nums">
                {formatCount(offer.likes, true)}
              </span>
            </Fact>
          )}
          {offer.updated_at && (
            <Fact label={offer.source === 'hf' ? 'Updated' : 'Published'}>
              <time dateTime={offer.updated_at}>
                {formatDate(offer.updated_at)}
              </time>
            </Fact>
          )}
          <Fact label="Source">
            <a
              href={offer.url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 underline-offset-4 hover:underline [&>svg]:size-3.5"
            >
              <BrandLogo
                name={offer.source === 'hf' ? 'huggingface' : 'civitai'}
                size={20}
              />
              {source}
              <ArrowUpRightIcon />
            </a>
          </Fact>
          <Advanced>
            {offer.file && (
              <Fact label="File">
                <span className="font-mono text-xs">{offer.file}</span>
              </Fact>
            )}
            {offer.version && <Fact label="Version">{offer.version}</Fact>}
            {license.spdx && (
              <Fact label="Licence id">
                <span className="font-mono text-xs">{license.spdx}</span>
              </Fact>
            )}
          </Advanced>
        </dl>
        {(terms.length > 0 || base.length > 0) && (
          <section className="space-y-2">
            <h3 className="text-xs font-medium text-muted-foreground">
              Licence
            </h3>
            <ul className="space-y-1.5 text-caption">
              {terms.map(term => (
                <li key={term}>{term}</li>
              ))}
            </ul>
            {base.length > 0 && (
              <p className="text-caption text-muted-foreground">
                It runs on {base.join('; ')}.
              </p>
            )}
          </section>
        )}
      </div>
      <div className="sticky bottom-0 mt-auto border-t bg-popover p-6">
        <Action offer={offer} found={found} onSettings={onSettings} />
      </div>
    </>
  );
}

/**
 * A search result in full, LoRA or checkpoint, and the one way to add it
 * to the library.
 */
export function LoraSheet({
  card,
  onClose,
  onSettings,
}: {
  card?: LibraryCard;
  onClose: () => void;
  /** Opens the library's settings, where an admin enters keys. */
  onSettings: () => void;
}) {
  const offer = useLibraryOffer(card);
  const found = importOf(
    useLibraryImports().data,
    card ?? {source: 'civitai', id: ''},
  );
  return (
    <SidePanel
      open={card !== undefined}
      onOpenChange={open => !open && onClose()}
    >
      {card &&
        (offer.isPending ? (
          <div className="flex flex-col gap-7 p-6">
            <div className="space-y-2 pr-8">
              <DialogTitle className="text-lg font-semibold tracking-tight">
                {card.name}
              </DialogTitle>
              <DialogDescription className="sr-only">
                Loading what it is and whether Bloom can add it.
              </DialogDescription>
              <Skeleton className="h-4 w-40" />
            </div>
            <LoraPicture card={card} className={PICTURE} />
            <Skeleton className="h-32 rounded-(--radius-item)" />
          </div>
        ) : offer.isError ? (
          <div className="flex flex-col gap-4 p-6">
            <DialogTitle className="pr-8 text-lg font-semibold tracking-tight">
              {card.name}
            </DialogTitle>
            <DialogDescription>
              {SOURCES[card.source]} didn’t say what this file is:{' '}
              {offer.error.message}
            </DialogDescription>
            <Button variant="secondary" onClick={() => void offer.refetch()}>
              <RotateCwIcon />
              Try again
            </Button>
          </div>
        ) : (
          <OfferBody offer={offer.data} found={found} onSettings={onSettings} />
        ))}
    </SidePanel>
  );
}

import {cn} from '@bloom/ui';
import {useBloom} from '@bloom/ui/react';
import {ImageIcon} from 'lucide-react';
import {useEffect, useState} from 'react';

/**
 * A file of the module's backend as an object URL: `<img src>` cannot
 * carry the module token, so pictures are fetched.
 */
export function useFile(path: string | null): string | undefined {
  const bloom = useBloom();
  const [url, setUrl] = useState<string>();
  useEffect(() => {
    if (!path) return;
    let made: string | undefined;
    let live = true;
    void bloom
      .fetch(path)
      .then(response => (response.ok ? response.blob() : null))
      .then(blob => {
        if (!blob || !live) return;
        made = URL.createObjectURL(blob);
        setUrl(made);
      })
      .catch(() => {});
    return () => {
      live = false;
      if (made) URL.revokeObjectURL(made);
      setUrl(undefined);
    };
  }, [bloom, path]);
  return url;
}

/**
 * A picture of the Lab, its thumbnail unless `full`; grey until it loads,
 * or `quiet`, nothing: what lies beneath it shows until then.
 */
export function Picture({
  id,
  alt,
  full = false,
  quiet = false,
  className,
}: {
  id: string;
  alt: string;
  full?: boolean;
  quiet?: boolean;
  className?: string;
}) {
  const url = useFile(`/pictures/${id}${full ? '' : '/thumbnail'}`);
  return url ? (
    <Shown src={url} alt={alt} className={cn('object-contain', className)} />
  ) : quiet ? null : (
    <span
      role="img"
      aria-label={alt}
      className={cn(
        'flex items-center justify-center bg-muted text-muted-foreground',
        className,
      )}
    >
      <ImageIcon className="size-5" />
    </span>
  );
}

/** An image that fades in once decoded, never blocking what is drawn. */
export function Shown({
  src,
  alt,
  className,
}: {
  src: string;
  alt: string;
  className?: string;
}) {
  const [loaded, setLoaded] = useState(false);
  return (
    <img
      src={src}
      alt={alt}
      decoding="async"
      onLoad={() => setLoaded(true)}
      className={cn(
        'transition-opacity duration-(--duration-fast) ease-out',
        loaded ? 'opacity-100' : 'opacity-0',
        className,
      )}
    />
  );
}

/** A file the person picked, as a data URL. */
export function dataUrlOf(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

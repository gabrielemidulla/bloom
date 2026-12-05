import {encode} from 'uqr';

import {cn} from '~/lib/utils';

/**
 * A QR code as one SVG path. Always dark on light, in both themes: scanners
 * are unreliable with inverted codes.
 */
function QrCode({value, className}: {value: string; className?: string}) {
  const {data, size} = encode(value, {border: 2});
  const path = data
    .flatMap((row, y) =>
      row.map((dark, x) => (dark ? `M${x} ${y}h1v1h-1z` : '')),
    )
    .join('');
  return (
    <svg
      viewBox={`0 0 ${size} ${size}`}
      role="img"
      aria-label="Pairing QR code"
      shapeRendering="crispEdges"
      className={cn(
        'rounded-xl bg-background text-foreground dark:bg-foreground dark:text-background',
        className,
      )}
    >
      <path d={path} fill="currentColor" />
    </svg>
  );
}

export {QrCode};

import {cn} from '~/lib/utils';

const PETALS = 6;
const RINGS = 7;

/**
 * Quiet artwork drawn from the Bloom icon's geometry: its six overlapping
 * petals, repeated outwards as hairlines like ripples.
 */
function Petals({className}: {className?: string}) {
  const rings = Array.from({length: RINGS}, (_, ring) => {
    const radius = 70 + ring * 38;
    return {radius, offset: radius * 0.62};
  });
  return (
    <svg
      viewBox="-500 -500 1000 1000"
      fill="none"
      stroke="currentColor"
      aria-hidden
      className={cn('pointer-events-none text-foreground', className)}
    >
      <defs>
        <radialGradient id="petals-fade">
          <stop offset="0.2" stopColor="white" />
          <stop offset="1" stopColor="white" stopOpacity="0" />
        </radialGradient>
        <mask id="petals-mask">
          <circle r="500" fill="url(#petals-fade)" />
        </mask>
      </defs>
      <g
        mask="url(#petals-mask)"
        strokeWidth="1"
        vectorEffect="non-scaling-stroke"
      >
        {rings.map(({radius, offset}) =>
          Array.from({length: PETALS}, (_, petal) => (
            <circle
              key={`${radius}-${petal}`}
              r={radius}
              cy={-offset}
              transform={`rotate(${(petal * 360) / PETALS})`}
            />
          )),
        )}
      </g>
    </svg>
  );
}

export {Petals};

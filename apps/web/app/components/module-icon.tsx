import {BoxIcon} from 'lucide-react';
import {DynamicIcon, iconNames, type IconName} from 'lucide-react/dynamic';

const KNOWN = new Set<string>(iconNames);

/** The lucide icon a module names in its manifest, or a box. */
function ModuleIcon({name, className}: {name: string; className?: string}) {
  if (!KNOWN.has(name)) return <BoxIcon className={className} />;
  return (
    <DynamicIcon
      name={name as IconName}
      className={className}
      // Holds the space while the icon's chunk loads.
      fallback={() => <span className={className} />}
    />
  );
}

export {ModuleIcon};

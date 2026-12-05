import {
  BotIcon,
  CableIcon,
  ServerIcon,
  SmartphoneIcon,
  UserIcon,
} from 'lucide-react';
import {useSearchParams} from 'react-router';

import {
  cn,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@bloom/ui';
import {SectionLabel} from '@bloom/ui/page';
import {GrantEditor} from '~/components/agent/grant-editor';
import {ConnectTools} from '~/components/settings/connect-tools';
import {Devices} from '~/components/settings/devices';
import {ProfileForm} from '~/components/settings/profile-form';
import {System} from '~/components/settings/system';
import {useCrumbs} from '~/components/shell/crumbs';
import {useCan} from '~/data/queries';

const SECTIONS = [
  {id: 'profile', label: 'Profile', icon: UserIcon},
  {id: 'assistant', label: 'Assistant', icon: BotIcon},
  {id: 'devices', label: 'Devices', icon: SmartphoneIcon},
  {id: 'tools', label: 'Connect your tools', icon: CableIcon},
  {id: 'system', label: 'System', icon: ServerIcon},
] as const;

type Section = (typeof SECTIONS)[number]['id'];

function Assistant() {
  return (
    <section>
      <SectionLabel icon={<BotIcon />} className="mb-4">
        What the assistant may do for you
      </SectionLabel>
      <GrantEditor />
    </section>
  );
}

const CONTENT: Record<Section, () => React.ReactNode> = {
  profile: ProfileForm,
  assistant: Assistant,
  devices: Devices,
  tools: ConnectTools,
  system: System,
};

export default function Settings() {
  const system = useCan('settings:read');
  const sections = SECTIONS.filter(
    section => section.id !== 'system' || system,
  );
  const [params, setParams] = useSearchParams();
  const asked = params.get('tab');
  const current: Section =
    sections.find(section => section.id === asked)?.id ?? 'profile';
  const label = sections.find(section => section.id === current)?.label;
  useCrumbs({label: 'Settings', to: '/settings'}, {label: label ?? ''});
  const Content = CONTENT[current];

  function go(section: string) {
    setParams(section === 'profile' ? {} : {tab: section}, {replace: true});
  }

  return (
    <div className="mx-auto grid w-full max-w-5xl gap-8 px-(--space-page) pt-(--space-page) pb-(--space-section) md:grid-cols-[13rem_minmax(0,1fr)] md:gap-12">
      <nav aria-label="Settings" className="hidden md:block">
        <ul className="sticky top-0 space-y-0.5">
          {sections.map(section => (
            <li key={section.id}>
              <button
                type="button"
                aria-current={current === section.id ? 'page' : undefined}
                onClick={() => go(section.id)}
                className={cn(
                  'flex h-9 w-full items-center gap-3 rounded-md px-2.5 text-left text-muted-foreground transition-colors duration-(--duration-fast) ease-out hover:bg-accent hover:text-foreground [&_svg]:size-4 [&_svg]:stroke-[1.75]',
                  current === section.id &&
                    'bg-accent font-medium text-foreground',
                )}
              >
                <section.icon aria-hidden />
                {section.label}
              </button>
            </li>
          ))}
        </ul>
      </nav>
      <div className="md:hidden">
        <Select value={current} onValueChange={go}>
          <SelectTrigger aria-label="Settings section">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {sections.map(section => (
              <SelectItem key={section.id} value={section.id}>
                <span className="flex items-center gap-2.5 [&_svg]:size-4">
                  <section.icon aria-hidden />
                  {section.label}
                </span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div key={current} className="max-w-2xl min-w-0 motion-enter">
        <Content />
      </div>
    </div>
  );
}

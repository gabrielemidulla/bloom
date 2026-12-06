import {
  BotIcon,
  CableIcon,
  ServerIcon,
  SmartphoneIcon,
  UserIcon,
} from 'lucide-react';
import {useSearchParams} from 'react-router';

import {Tabs, TabsContent, TabsList, TabsTrigger} from '@bloom/ui';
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

  return (
    <Tabs
      value={current}
      onValueChange={next =>
        setParams(next === 'profile' ? {} : {tab: next}, {replace: true})
      }
    >
      <div className="sticky top-0 z-10 mx-auto w-full max-w-5xl bg-background px-(--space-page) pt-4">
        {/* On a phone the tabs scroll; the fade says there are more. */}
        <TabsList className="max-sm:max-w-full max-sm:overflow-x-auto max-sm:[mask-image:linear-gradient(to_right,black_calc(100%-2rem),transparent)] max-sm:[scrollbar-width:none]">
          {sections.map(section => (
            <TabsTrigger key={section.id} value={section.id}>
              <section.icon />
              {section.label}
            </TabsTrigger>
          ))}
        </TabsList>
      </div>
      <div className="mx-auto w-full max-w-5xl px-(--space-page) pb-(--space-section)">
        {sections.map(section => {
          const Content = CONTENT[section.id];
          return (
            <TabsContent
              key={section.id}
              value={section.id}
              className="max-w-2xl"
            >
              <Content />
            </TabsContent>
          );
        })}
      </div>
    </Tabs>
  );
}

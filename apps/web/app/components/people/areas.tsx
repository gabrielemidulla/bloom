import {
  BoxesIcon,
  DownloadIcon,
  EyeIcon,
  LayoutGridIcon,
  PlayIcon,
  PlugIcon,
  ScrollTextIcon,
  ServerIcon,
  SettingsIcon,
  SlidersHorizontalIcon,
  SparklesIcon,
  UnplugIcon,
  UsersIcon,
  WrenchIcon,
  type LucideIcon,
} from 'lucide-react';

/**
 * Permissions grouped by what they are about, with the words people see.
 * The role editor and the assistant's permissions show the same groups.
 */
export interface Area {
  id: string;
  label: string;
  icon: LucideIcon;
  permissions: string[];
}

export const AREAS: Area[] = [
  {
    id: 'modules',
    label: 'Modules',
    icon: LayoutGridIcon,
    permissions: ['modules:read', 'modules:use', 'modules:manage'],
  },
  {
    id: 'models',
    label: 'Models',
    icon: BoxesIcon,
    permissions: ['models:read', 'models:manage', 'models:choose'],
  },
  {
    id: 'assistant',
    label: 'Assistant and connectors',
    icon: PlugIcon,
    permissions: ['agent:use', 'connectors:use', 'connectors:manage'],
  },
  {
    id: 'people',
    label: 'People',
    icon: UsersIcon,
    permissions: ['users:manage'],
  },
  {
    id: 'system',
    label: 'System',
    icon: ServerIcon,
    permissions: ['settings:read', 'settings:manage', 'audit:read'],
  },
];

/** Each permission as a row: an icon, a label and a hint of a few words. */
export const PERMISSION_COPY: Record<
  string,
  {icon: LucideIcon; label: string; hint: string; agentHint: string}
> = {
  'modules:read': {
    icon: EyeIcon,
    label: 'See modules',
    hint: 'List the modules they may open',
    agentHint: 'Look up modules and their state',
  },
  'modules:use': {
    icon: PlayIcon,
    label: 'Use modules',
    hint: 'Open modules and use their tools',
    agentHint: 'Use the tools modules offer',
  },
  'modules:manage': {
    icon: WrenchIcon,
    label: 'Manage modules',
    hint: 'Install, configure and remove modules',
    agentHint: 'Enable, configure and remove modules',
  },
  'models:read': {
    icon: EyeIcon,
    label: 'See models',
    hint: 'Catalog, hardware, downloads, storage',
    agentHint: 'Look up models, hardware and storage',
  },
  'models:manage': {
    icon: DownloadIcon,
    label: 'Manage models',
    hint: 'Download, delete and assign models',
    agentHint: 'Download, assign and unload models',
  },
  'models:choose': {
    icon: SlidersHorizontalIcon,
    label: 'Choose models and parameters',
    hint: 'Per chat and per image',
    agentHint: '',
  },
  'agent:use': {
    icon: SparklesIcon,
    label: 'Use the assistant’s tools',
    hint: 'Let the assistant act for them',
    agentHint: '',
  },
  'connectors:use': {
    icon: PlugIcon,
    label: 'Use connectors',
    hint: 'Add their own, use shared ones',
    agentHint: 'Use the tools of your connectors',
  },
  'connectors:manage': {
    icon: UnplugIcon,
    label: 'Manage connectors',
    hint: 'Add connectors for everyone',
    agentHint: 'Change connectors for everyone',
  },
  'users:manage': {
    icon: UsersIcon,
    label: 'Manage people',
    hint: 'Invite people, edit roles',
    agentHint: 'Look up the people on this Bloom',
  },
  'settings:read': {
    icon: EyeIcon,
    label: 'See system information',
    hint: 'Name, version and health',
    agentHint: 'Look up this Bloom’s name and health',
  },
  'settings:manage': {
    icon: SettingsIcon,
    label: 'Manage the instance',
    hint: 'Change instance-wide settings',
    agentHint: '',
  },
  'audit:read': {
    icon: ScrollTextIcon,
    label: 'See all activity',
    hint: 'Every tool call, by anyone',
    agentHint: '',
  },
};

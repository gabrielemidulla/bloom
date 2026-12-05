import {
  AudioLinesIcon,
  BoxIcon,
  ImageIcon,
  MessageSquareIcon,
  MicIcon,
  WaypointsIcon,
} from 'lucide-react';

import type {Capability} from '~/data/types';

export const CAPABILITIES: Record<
  Capability,
  {label: string; icon: React.ComponentType<{className?: string}>}
> = {
  chat: {label: 'Chat', icon: MessageSquareIcon},
  embed: {label: 'Embeddings', icon: WaypointsIcon},
  stt: {label: 'Speech to text', icon: MicIcon},
  tts: {label: 'Text to speech', icon: AudioLinesIcon},
  image: {label: 'Images', icon: ImageIcon},
};

/** A capability's label and icon; an unknown one is shown as it is named. */
export function capability(name: string) {
  return CAPABILITIES[name as Capability] ?? {label: name, icon: BoxIcon};
}

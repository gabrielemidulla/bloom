import type {
  CatalogModel,
  Device,
  Hardware,
  Invitation,
  LoadedModel,
  LogLine,
  ModelPlan,
  Module,
  ModuleSettings,
  RoleBinding,
  SystemInfo,
  User,
} from '../types';

const GB = 1_000_000_000;
const MB = 1_000_000;

export function ago(minutes: number): string {
  return new Date(Date.now() - minutes * 60_000).toISOString();
}

export const system: SystemInfo = {
  version: '0.1.0',
  instanceName: 'Bloom at home',
  urls: ['http://192.168.1.24:4100', 'http://bloom.local:4100'],
  os: 'Debian 13 · Linux 6.12',
  startedAt: ago(60 * 26),
  dataDir: '/var/lib/bloom',
};

export const users: User[] = [
  {
    id: 'u1',
    name: 'Ada Marchetti',
    email: 'ada@example.com',
    role: 'admin',
    createdAt: ago(60 * 24 * 41),
  },
  {
    id: 'u2',
    name: 'Tomás Rivera',
    email: 'tomas@example.com',
    role: 'member',
    createdAt: ago(60 * 24 * 12),
  },
  {
    id: 'u3',
    name: 'Lin Zhao',
    email: 'lin@example.com',
    role: 'member',
    createdAt: ago(60 * 24 * 3),
  },
];

export const invitations: Invitation[] = [
  {
    id: 'i1',
    email: 'noor@example.com',
    role: 'member',
    url: 'http://bloom.local:4100/invite/8fK2pQ7vXw',
    createdAt: ago(60 * 5),
    expiresAt: ago(-60 * 24 * 6),
  },
];

export const devices: Device[] = [
  {
    id: 'd1',
    name: 'Ada’s iPhone',
    platform: 'ios',
    createdAt: ago(60 * 24 * 30),
    lastSeenAt: ago(14),
  },
  {
    id: 'd2',
    name: 'Pixel 9',
    platform: 'android',
    createdAt: ago(60 * 24 * 8),
    lastSeenAt: ago(60 * 24 * 2),
  },
];

export const hardware: Hardware = {
  cpu: {name: 'AMD Ryzen 7 7700X', threads: 16},
  ram: {totalBytes: 32 * GB, usedBytes: 11.4 * GB},
  gpus: [
    {
      id: 'gpu0',
      name: 'NVIDIA GeForce RTX 4070',
      vramTotalBytes: 12 * GB,
      vramUsedBytes: 7.5 * GB,
    },
  ],
};

export const modules: Module[] = [
  {
    id: 'chat',
    name: 'Chat',
    description: 'Talk to the models running on this machine.',
    version: '0.3.1',
    icon: 'message-circle',
    state: 'running',
    reason: null,
    source: 'modules/chat',
    permissions: ['models'],
    hasUi: true,
    idleTimeout: 600,
  },
  {
    id: 'voice-notes',
    name: 'Voice notes',
    description: 'Record a thought, get a summary.',
    version: '0.1.0',
    icon: 'mic',
    state: 'idle',
    reason: null,
    source: 'modules/voice-notes',
    permissions: ['models', 'events'],
    hasUi: true,
    idleTimeout: 600,
  },
  {
    id: 'documents',
    name: 'Documents',
    description: 'Ask questions about your own files.',
    version: '0.2.0',
    icon: 'file-search',
    state: 'blocked',
    reason:
      'The “embedder” slot needs an embedding model and none is downloaded. Download one in Models, then enable again.',
    source: 'https://github.com/bloom-garden/documents@v0.2.0',
    permissions: ['models'],
    hasUi: true,
    idleTimeout: 600,
  },
  {
    id: 'journal',
    name: 'Journal',
    description: 'A private daily journal with gentle prompts.',
    version: '0.1.2',
    icon: 'notebook-pen',
    state: 'failed',
    reason:
      'It stopped three times in a row while starting. The last error was “ModuleNotFoundError: No module named dateparser”. Check the logs, then enable it again.',
    source: 'https://github.com/lin-zhao/bloom-journal@main',
    permissions: ['models', 'events'],
    hasUi: true,
    idleTimeout: 0,
  },
  {
    id: 'read-aloud',
    name: 'Read aloud',
    description: 'Turn any text into natural speech.',
    version: '0.1.0',
    icon: 'audio-lines',
    state: 'disabled',
    reason: null,
    source: 'modules/read-aloud',
    permissions: ['models'],
    hasUi: true,
    idleTimeout: 300,
  },
];

/** What `POST /modules` returns for any source in the fixtures. */
export const installable: Module = {
  id: 'meeting-minutes',
  name: 'Meeting minutes',
  description: 'Transcribe a meeting and get decisions and action items.',
  version: '0.4.0',
  icon: 'users-round',
  state: 'disabled',
  reason: null,
  source: '',
  permissions: ['models', 'events'],
  hasUi: true,
  idleTimeout: 600,
};

export const plans: Record<string, ModelPlan> = {
  'meeting-minutes': {
    downloadBytes: 274 * MB,
    freeDiskBytes: 412 * GB,
    canEnable: true,
    slots: [
      {
        slot: 'summarizer',
        capability: 'chat',
        required: true,
        status: 'ready',
        model: 'Qwen2.5 7B Instruct',
        variant: 'Q4_K_M',
        device: 'RTX 4070',
        memoryBytes: 5.6 * GB,
        downloadBytes: 0,
        license: 'Apache-2.0',
        sharedWith: ['chat.default', 'voice-notes.summarizer'],
        reason: null,
      },
      {
        slot: 'transcriber',
        capability: 'stt',
        required: true,
        status: 'ready',
        model: 'Whisper large-v3 turbo',
        variant: 'float16',
        device: 'RTX 4070',
        memoryBytes: 1.9 * GB,
        downloadBytes: 0,
        license: 'MIT',
        sharedWith: ['stt.default'],
        reason: null,
      },
      {
        slot: 'search',
        capability: 'embed',
        required: true,
        status: 'download',
        model: 'Nomic Embed Text v1.5',
        variant: 'Q8_0',
        device: 'CPU',
        memoryBytes: 0.4 * GB,
        downloadBytes: 274 * MB,
        license: 'Apache-2.0',
        sharedWith: [],
        reason: null,
      },
      {
        slot: 'reasoner',
        capability: 'chat',
        required: false,
        status: 'unsatisfied',
        model: null,
        variant: null,
        device: null,
        memoryBytes: 0,
        downloadBytes: 0,
        license: null,
        sharedWith: [],
        reason:
          'Needs a GPU with 24 GB of memory. The largest here has 12 GB. The module works without it.',
      },
    ],
  },
};

export const fallbackPlan: ModelPlan = {
  downloadBytes: 0,
  freeDiskBytes: 412 * GB,
  canEnable: true,
  slots: [plans['meeting-minutes'].slots[0]],
};

export const settings: ModuleSettings = {
  schema: {
    type: 'object',
    properties: {
      language: {
        type: 'string',
        title: 'Spoken language',
        description: 'Leave on auto to detect it from each recording.',
        enum: ['auto', 'en', 'it', 'es', 'de', 'fr'],
        default: 'auto',
      },
      summary_style: {
        type: 'string',
        title: 'Summary style',
        enum: ['bullets', 'paragraph'],
        default: 'bullets',
      },
      max_minutes: {
        type: 'integer',
        title: 'Longest recording',
        description: 'In minutes. Longer recordings are split.',
        minimum: 1,
        maximum: 240,
        default: 30,
      },
      keep_audio: {
        type: 'boolean',
        title: 'Keep the audio',
        description: 'Store the original recording next to its transcript.',
        default: true,
      },
      webhook_url: {
        type: 'string',
        format: 'uri',
        title: 'Webhook',
        description: 'Optional. Called with the summary when a note is ready.',
      },
    },
    required: ['language', 'max_minutes'],
  },
  values: {
    language: 'auto',
    summary_style: 'bullets',
    max_minutes: 30,
    keep_audio: true,
  },
};

export const logs: LogLine[] = [
  {time: ago(34), level: 'info', message: 'Starting voice-notes 0.1.0'},
  {time: ago(34), level: 'info', message: 'Applied 2 migrations'},
  {time: ago(34), level: 'info', message: 'Ready on unix socket'},
  {time: ago(21), level: 'info', message: 'POST /notes 201 (ada@example.com)'},
  {
    time: ago(21),
    level: 'debug',
    message: 'transcriber → stt.default, 48.2 s of audio',
  },
  {time: ago(20), level: 'info', message: 'Transcribed in 3.1 s'},
  {
    time: ago(20),
    level: 'warning',
    message: 'summarizer queued for 1.4 s: device busy',
  },
  {time: ago(20), level: 'info', message: 'Summarised note 0192 in 2.7 s'},
  {time: ago(9), level: 'info', message: 'Idle for 600 s, stopping'},
];

function variant(
  id: string,
  label: string,
  sizeBytes: number,
  memoryBytes: number,
  fit: 'gpu' | 'cpu' | 'none',
  downloaded = false,
  fitReason: string | null = null,
) {
  return {id, label, sizeBytes, memoryBytes, fit, fitReason, downloaded};
}

export const catalog: CatalogModel[] = [
  {
    id: 'qwen2.5-7b-instruct',
    name: 'Qwen2.5 7B Instruct',
    description: 'A fast, capable all-rounder. A good default.',
    capability: 'chat',
    license: 'Apache-2.0',
    features: ['json_schema', 'tools'],
    variants: [
      variant('qwen2.5-7b:q4_k_m', 'Q4_K_M', 4.7 * GB, 5.6 * GB, 'gpu', true),
      variant('qwen2.5-7b:q8_0', 'Q8_0', 8.1 * GB, 9.2 * GB, 'gpu'),
    ],
  },
  {
    id: 'llama-3.1-8b-instruct',
    name: 'Llama 3.1 8B Instruct',
    description: 'Meta’s small general-purpose model.',
    capability: 'chat',
    license: 'Llama 3.1 Community',
    features: ['tools'],
    variants: [
      variant('llama-3.1-8b:q4_k_m', 'Q4_K_M', 4.9 * GB, 5.8 * GB, 'gpu', true),
    ],
  },
  {
    id: 'gemma-3-27b',
    name: 'Gemma 3 27B',
    description: 'Stronger reasoning and long context, at a cost in speed.',
    capability: 'chat',
    license: 'Gemma',
    features: ['json_schema'],
    variants: [
      variant(
        'gemma-3-27b:q4_k_m',
        'Q4_K_M',
        16.5 * GB,
        18.9 * GB,
        'cpu',
        false,
        'Too large for the RTX 4070 (12 GB). It runs on the CPU, slowly.',
      ),
    ],
  },
  {
    id: 'llama-3.3-70b',
    name: 'Llama 3.3 70B',
    description: 'Workstation-class quality.',
    capability: 'chat',
    license: 'Llama 3.3 Community',
    features: ['json_schema', 'tools'],
    variants: [
      variant(
        'llama-3.3-70b:q4_k_m',
        'Q4_K_M',
        42.5 * GB,
        46 * GB,
        'none',
        false,
        'Needs 46 GB of memory. This machine has 32 GB of RAM and 12 GB of GPU memory.',
      ),
    ],
  },
  {
    id: 'nomic-embed-text-v1.5',
    name: 'Nomic Embed Text v1.5',
    description: 'Small, accurate embeddings for search.',
    capability: 'embed',
    license: 'Apache-2.0',
    features: [],
    variants: [
      variant('nomic-embed-text:q8_0', 'Q8_0', 274 * MB, 0.4 * GB, 'gpu'),
    ],
  },
  {
    id: 'bge-m3',
    name: 'BGE-M3',
    description: 'Multilingual embeddings, over a hundred languages.',
    capability: 'embed',
    license: 'MIT',
    features: [],
    variants: [variant('bge-m3:q8_0', 'Q8_0', 1.2 * GB, 1.5 * GB, 'gpu')],
  },
  {
    id: 'whisper-large-v3-turbo',
    name: 'Whisper large-v3 turbo',
    description: 'Accurate transcription in many languages.',
    capability: 'stt',
    license: 'MIT',
    features: [],
    variants: [
      variant(
        'whisper-turbo:float16',
        'float16',
        1.6 * GB,
        1.9 * GB,
        'gpu',
        true,
      ),
    ],
  },
  {
    id: 'whisper-small',
    name: 'Whisper small',
    description: 'Light transcription for machines without a GPU.',
    capability: 'stt',
    license: 'MIT',
    features: [],
    variants: [
      variant('whisper-small:int8', 'int8', 488 * MB, 0.9 * GB, 'gpu'),
    ],
  },
  {
    id: 'kokoro-82m',
    name: 'Kokoro 82M',
    description: 'Natural speech from a tiny model.',
    capability: 'tts',
    license: 'Apache-2.0',
    features: [],
    variants: [variant('kokoro:v1', 'v1.0', 330 * MB, 0.6 * GB, 'cpu', true)],
  },
];

export const roles: RoleBinding[] = [
  {
    role: 'chat.default',
    capability: 'chat',
    moduleId: null,
    variantId: 'qwen2.5-7b:q4_k_m',
  },
  {role: 'embed.default', capability: 'embed', moduleId: null, variantId: null},
  {
    role: 'stt.default',
    capability: 'stt',
    moduleId: null,
    variantId: 'whisper-turbo:float16',
  },
  {
    role: 'tts.default',
    capability: 'tts',
    moduleId: null,
    variantId: 'kokoro:v1',
  },
  {
    role: 'voice-notes.summarizer',
    capability: 'chat',
    moduleId: 'voice-notes',
    variantId: 'qwen2.5-7b:q4_k_m',
  },
  {
    role: 'voice-notes.transcriber',
    capability: 'stt',
    moduleId: 'voice-notes',
    variantId: 'whisper-turbo:float16',
  },
];

export const loaded: LoadedModel[] = [
  {
    id: 'l1',
    variantId: 'qwen2.5-7b:q4_k_m',
    name: 'Qwen2.5 7B Instruct · Q4_K_M',
    device: 'RTX 4070',
    memoryBytes: 5.6 * GB,
    pinned: true,
    busy: true,
    roles: ['chat.default', 'voice-notes.summarizer'],
    lastUsedAt: ago(0),
  },
  {
    id: 'l2',
    variantId: 'whisper-turbo:float16',
    name: 'Whisper large-v3 turbo · float16',
    device: 'RTX 4070',
    memoryBytes: 1.9 * GB,
    pinned: false,
    busy: false,
    roles: ['stt.default', 'voice-notes.transcriber'],
    lastUsedAt: ago(3),
  },
];

export const freeDiskBytes = 412 * GB;

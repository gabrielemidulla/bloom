import {useState} from 'react';

import {
  ApprovalRequest,
  Composer,
  CopyButton,
  ErrorRow,
  Markdown,
  Message,
  ReasoningRow,
  Steps,
  StoppedRow,
  ThinkingMark,
  ThinkToggle,
  type ToolCallView,
} from '@bloom/ui/chat';

const ANSWER = `Three modules run here:

| Module | State |
| --- | --- |
| Assistant | running |
| Voice | idle |

To restart one from a script:

\`\`\`python
import httpx

# An admin's access token, from Settings.
httpx.post("http://bloom.local/api/v1/modules/voice/enable", headers=AUTH)
\`\`\``;

const STEPS: ToolCallView[] = [
  {
    id: '1',
    title: 'List Modules',
    name: 'core.list_modules',
    risk: 'read',
    status: 'ok',
    summary: '[{"name": "Assistant"}, {"name": "Voice"}, {"name": "Images"}]',
  },
  {
    id: '2',
    title: 'Get Module Logs',
    name: 'core.get_module_logs',
    risk: 'read',
    status: 'running',
    args: {module_id: 'voice'},
  },
  {
    id: '3',
    title: 'Create Note',
    risk: 'write',
    status: 'denied',
  },
  {
    id: '4',
    title: 'Enable Module',
    risk: 'write',
    status: 'error',
    summary: 'The module could not start: its dependencies failed to install.',
  },
  {id: '5', title: 'Send Email', risk: 'write', status: 'expired'},
];

const WAITING: ToolCallView = {
  id: '6',
  title: 'Disable Module',
  risk: 'write',
  status: 'awaiting_approval',
  expiresAt: new Date(Date.now() + 9 * 60_000).toISOString(),
};

/** The chat's parts from `@bloom/ui/chat`, for the design page. */
export function ChatSamples() {
  const [text, setText] = useState('');
  const [thinking, setThinking] = useState(false);
  const [since] = useState(() => Date.now() - 5000);
  return (
    <div className="grid items-start gap-10 lg:grid-cols-2">
      <ol className="flex flex-col gap-6">
        <Message role="user">What runs on this Bloom?</Message>
        <Message role="assistant" last actions={<CopyButton text={ANSWER} />}>
          <ReasoningRow
            text="They ask what runs; list the modules."
            seconds={4}
          />
          <Steps calls={STEPS.slice(0, 1)} />
          <Markdown text={ANSWER} />
        </Message>
      </ol>
      <div className="flex flex-col gap-6">
        <Composer
          value={text}
          onValueChange={setText}
          onSend={() => setText('')}
          placeholder="Reply to Bloom"
          tools={<ThinkToggle on={thinking} onChange={setThinking} />}
        />
        <Steps calls={STEPS} limit={5} />
        <ApprovalRequest call={WAITING} onReview={() => {}} />
        <ThinkingMark since={since} />
        <ErrorRow
          message="The GPU is busy. Try again in a moment."
          action="Try again"
          onAction={() => {}}
        />
        <StoppedRow onContinue={() => {}} />
      </div>
    </div>
  );
}

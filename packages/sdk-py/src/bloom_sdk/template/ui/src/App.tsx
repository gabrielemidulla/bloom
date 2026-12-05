import {Button, Card, Field, Input, Spinner} from '@bloom/ui';
import {Page, PageHeader} from '@bloom/ui/page';
import {useApi, useBloom} from '@bloom/ui/react';
import {SparklesIcon} from 'lucide-react';
import {useEffect, useState} from 'react';

import {getGreeting, writePoem} from './api';
import {client} from './api/client.gen';

/** What a failed request says, for a toast. */
function describe(error: unknown): string {
  const detail = (error as {detail?: unknown} | null)?.detail;
  return typeof detail === 'string' ? detail : 'Something went wrong.';
}

export function App() {
  const bloom = useBloom();
  useApi(client);
  const [greeting, setGreeting] = useState('');
  const [topic, setTopic] = useState('');
  const [poem, setPoem] = useState('');
  const [writing, setWriting] = useState(false);

  useEffect(() => {
    getGreeting().then(
      ({message}) => setGreeting(message),
      error => bloom.toast(describe(error), 'error'),
    );
  }, [bloom]);

  async function write(event: React.FormEvent) {
    event.preventDefault();
    setWriting(true);
    try {
      setPoem((await writePoem({poemRequest: {topic}})).text);
    } catch (error) {
      bloom.toast(describe(error), 'error');
    } finally {
      setWriting(false);
    }
  }

  return (
    <Page className="max-w-2xl">
      <PageHeader
        title={greeting || ' '}
        description="Name anything; get four cheerful lines about it."
      />
      <form onSubmit={write} className="flex items-end gap-2">
        <Field label="A poem about" className="flex-1">
          {id => (
            <Input
              id={id}
              value={topic}
              onChange={event => setTopic(event.target.value)}
              placeholder="the sea at night"
              required
              maxLength={200}
            />
          )}
        </Field>
        <Button type="submit" disabled={writing || !topic.trim()}>
          {writing ? <Spinner /> : <SparklesIcon />}
          Write
        </Button>
      </form>
      {poem && (
        <Card className="mt-8 motion-enter">
          <p className="text-[0.9375rem] leading-7 whitespace-pre-line">
            {poem}
          </p>
        </Card>
      )}
    </Page>
  );
}

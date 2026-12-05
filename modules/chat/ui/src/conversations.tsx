import {Button, Input} from '@bloom/ui';
import {useBloom} from '@bloom/ui/react';
import {PencilIcon, PlusIcon, Trash2Icon, XIcon} from 'lucide-react';
import {useState} from 'react';

import {deleteConversation, renameConversation, type Conversation} from './api';

function Row({
  conversation,
  current,
  onOpen,
  onChange,
  onDelete,
}: {
  conversation: Conversation;
  current: boolean;
  onOpen: () => void;
  onChange: (conversation: Conversation) => void;
  onDelete: () => void;
}) {
  const bloom = useBloom();
  const [editing, setEditing] = useState(false);
  const title = conversation.title || 'New chat';

  async function rename(next: string) {
    setEditing(false);
    const trimmed = next.trim();
    if (!trimmed || trimmed === conversation.title) return;
    try {
      onChange(
        await renameConversation({
          conversation_id: conversation.id,
          conversationIn: {title: trimmed},
        }),
      );
    } catch {
      bloom.toast('Could not rename the conversation.', 'error');
    }
  }

  async function remove() {
    const confirmed = await bloom.confirm({
      title: 'Delete this conversation?',
      message: `“${title}” and its messages are deleted for good.`,
      confirmLabel: 'Delete',
      destructive: true,
    });
    if (!confirmed) return;
    try {
      await deleteConversation({conversation_id: conversation.id});
    } catch {
      bloom.toast('Could not delete the conversation.', 'error');
      return;
    }
    onDelete();
  }

  if (editing) {
    return (
      <li>
        <Input
          autoFocus
          defaultValue={conversation.title}
          maxLength={200}
          aria-label="Conversation title"
          className="h-9"
          onFocus={event => event.target.select()}
          onBlur={event => void rename(event.target.value)}
          onKeyDown={event => {
            if (event.key === 'Enter') void rename(event.currentTarget.value);
            if (event.key === 'Escape') setEditing(false);
          }}
        />
      </li>
    );
  }
  return (
    <li
      aria-current={current ? 'page' : undefined}
      className="group flex items-center rounded-md transition-colors hover:bg-accent aria-[current]:bg-accent"
    >
      <button
        type="button"
        onClick={onOpen}
        className="h-9 min-w-0 flex-1 truncate px-3 text-left text-muted-foreground transition-colors group-hover:text-foreground group-aria-[current]:text-foreground"
      >
        {title}
      </button>
      <div className="flex pr-1 opacity-0 transition-opacity group-focus-within:opacity-100 group-hover:opacity-100 pointer-coarse:opacity-100">
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Rename"
          title="Rename"
          className="size-7 text-muted-foreground hover:text-foreground"
          onClick={() => setEditing(true)}
        >
          <PencilIcon className="size-3.5" />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label="Delete"
          title="Delete"
          className="size-7 text-muted-foreground hover:text-destructive"
          onClick={remove}
        >
          <Trash2Icon className="size-3.5" />
        </Button>
      </div>
    </li>
  );
}

/** The person's conversations, newest first, and a way to start one. */
export function Conversations({
  conversations,
  current,
  onNew,
  onOpen,
  onClose,
  onChange,
  onDelete,
}: {
  conversations: Conversation[];
  current?: string;
  onNew: () => void;
  onOpen: (id: string) => void;
  onClose: () => void;
  onChange: (conversation: Conversation) => void;
  onDelete: (id: string) => void;
}) {
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 px-3 py-5">
      <div className="flex gap-2 px-1">
        <Button
          variant="secondary"
          className="flex-1 justify-start"
          onClick={onNew}
        >
          <PlusIcon />
          New chat
        </Button>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Close conversations"
          className="text-muted-foreground md:hidden"
          onClick={onClose}
        >
          <XIcon />
        </Button>
      </div>
      {conversations.length ? (
        <ol className="flex min-h-0 flex-col gap-0.5 overflow-y-auto">
          {conversations.map(conversation => (
            <Row
              key={conversation.id}
              conversation={conversation}
              current={conversation.id === current}
              onOpen={() => onOpen(conversation.id)}
              onChange={onChange}
              onDelete={() => onDelete(conversation.id)}
            />
          ))}
        </ol>
      ) : (
        <p className="px-4 text-muted-foreground">
          Your conversations appear here.
        </p>
      )}
    </div>
  );
}

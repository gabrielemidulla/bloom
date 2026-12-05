/**
 * @fileoverview Chat's page: a list of conversations, the open one, and a
 * composer. Replies stream in over server-sent events and render as
 * Markdown as they are written. The open conversation is the page's route,
 * `/c/<id>`, so it can be linked to and survives a reload.
 */

import {connect} from '/sdk/v1/bloom.js';

import {icon} from './icons.js';
import {renderMarkdown} from './markdown.js';

const bloom = await connect();

/** @const */
const view = {
  app: document.querySelector('.app'),
  conversations: document.getElementById('conversations'),
  title: document.getElementById('title'),
  scroller: document.getElementById('scroller'),
  empty: document.getElementById('empty'),
  greeting: document.getElementById('greeting'),
  messages: document.getElementById('messages'),
  composer: document.getElementById('composer'),
  input: document.getElementById('input'),
  send: document.getElementById('send'),
};

/** What people read when the model cannot answer, by problem code. */
const PROBLEMS = {
  model_not_downloaded: [
    'The chat model is still downloading.',
    'Chat answers as soon as it is ready. You can follow the download ' +
      'on the Models page.',
  ],
  role_not_bound: [
    'No chat model is set up yet.',
    'An admin can choose one on the Models page.',
  ],
  variant_not_in_catalog: [
    'The chat model was removed.',
    'An admin can choose another one on the Models page.',
  ],
  insufficient_memory: [
    'There is not enough memory to run the chat model right now.',
    'Try again when the machine is less busy, or ask an admin for a ' +
      'smaller model.',
  ],
  queue_full: ['The model is busy answering others.', 'Try again in a moment.'],
  engine_failed: [
    'The chat model could not start.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  engine_error: [
    'The chat model stopped while answering.',
    'Try again. If it keeps failing, an admin can look at the Models page.',
  ],
  empty_answer: [
    'The model returned an empty answer.',
    'Try again. Your question was not saved.',
  ],
  already_answering: [
    'Chat is still answering in this conversation.',
    'Wait for the reply, or stop it.',
  ],
  offline: [
    'Bloom cannot be reached.',
    'Check your connection, then try again.',
  ],
};

/** Problems the Models page can explain or fix. */
const MODEL_PROBLEMS = new Set([
  'model_not_downloaded',
  'role_not_bound',
  'variant_not_in_catalog',
  'engine_failed',
  'engine_error',
]);

const state = {
  /** @type {!Array<{id: string, title: string}>} */
  conversations: [],
  /** @type {?string} The open conversation. */
  current: null,
  /**
   * The reply being written, if any.
   * @type {?{conversation: string, text: string, question: !Element,
   *     answer: !Element, content: !Element, frame: number}}
   */
  reply: null,
};

const coarsePointer = window.matchMedia('(pointer: coarse)');

/**
 * Returns the conversation id in a route, or null for a new conversation.
 * @param {string} route
 * @return {?string}
 */
function conversationOf(route) {
  return /^\/c\/([\w-]+)$/.exec(route)?.[1] ?? null;
}

/**
 * Creates an element with a class and optional text.
 * @param {string} tag
 * @param {string} className
 * @param {string=} text
 * @return {!HTMLElement}
 */
function el(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/**
 * Creates a small icon button.
 * @param {string} name The icon.
 * @param {string} label What it does, for screen readers and tooltips.
 * @param {function(!Event)} onClick
 * @return {!HTMLButtonElement}
 */
function iconButton(name, label, onClick) {
  const button = el('button', 'ghost icon-button');
  button.type = 'button';
  button.title = label;
  button.setAttribute('aria-label', label);
  button.append(icon(name));
  button.addEventListener('click', onClick);
  return button;
}

/**
 * Copies text to the clipboard, falling back on the older way when the
 * frame may not use the Clipboard API.
 * @param {string} text
 * @return {!Promise<void>}
 */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = el('textarea', 'offscreen');
    area.value = text;
    document.body.append(area);
    area.select();
    const copied = document.execCommand('copy');
    area.remove();
    if (!copied) throw new Error('Copying is not allowed here.');
  }
}

/**
 * Copies text and shows it on the button for a moment.
 * @param {!HTMLButtonElement} button
 * @param {string} text
 */
async function copyFrom(button, text) {
  try {
    await copyText(text);
  } catch {
    bloom.toast(
      'Could not copy. Select the text and copy it instead.',
      'error',
    );
    return;
  }
  button.replaceChildren(icon('check'));
  setTimeout(() => button.replaceChildren(icon('copy')), 1500);
}

/** Whether the thread is scrolled to (nearly) its end. */
function pinnedToEnd() {
  const {scrollHeight, scrollTop, clientHeight} = view.scroller;
  return scrollHeight - scrollTop - clientHeight < 64;
}

function scrollToEnd() {
  view.scroller.scrollTop = view.scroller.scrollHeight;
}

/** Shows the title of the open conversation, here and in the dashboard. */
function showTitle() {
  const conversation = state.conversations.find(c => c.id === state.current);
  const title = conversation?.title || (state.current ? 'New chat' : 'Chat');
  view.title.textContent = title;
  bloom.setTitle(title);
}

function renderConversations() {
  const items = state.conversations.map(conversation => {
    const item = el('div', 'conversation');
    if (conversation.id === state.current) {
      item.setAttribute('aria-current', 'page');
    }
    const link = el(
      'button',
      'conversation-title',
      conversation.title || 'New chat',
    );
    link.type = 'button';
    link.addEventListener('click', () => {
      closeSidebar();
      bloom.navigate(`/c/${conversation.id}`);
    });
    const actions = el('div', 'conversation-actions');
    actions.append(
      iconButton('pencil', 'Rename', () => rename(conversation, item)),
      iconButton('trash', 'Delete', () => remove(conversation)),
    );
    item.append(link, actions);
    return item;
  });
  if (!items.length) {
    items.push(
      el('p', 'muted sidebar-empty', 'Your conversations appear here.'),
    );
  }
  view.conversations.replaceChildren(...items);
}

/**
 * Lets the user retitle a conversation in place.
 * @param {{id: string, title: string}} conversation
 * @param {!Element} item Its row in the list.
 */
function rename(conversation, item) {
  const input = el('input', 'rename');
  input.value = conversation.title;
  input.maxLength = 200;
  input.setAttribute('aria-label', 'Conversation title');
  let done = false;
  const finish = async save => {
    if (done) return;
    done = true;
    const title = input.value.trim();
    if (save && title && title !== conversation.title) {
      try {
        const renamed = await bloom.api.patch(
          `/conversations/${conversation.id}`,
          {title},
        );
        conversation.title = renamed.title;
      } catch {
        bloom.toast('Could not rename the conversation.', 'error');
      }
    }
    renderConversations();
    showTitle();
  };
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter') finish(true);
    if (event.key === 'Escape') finish(false);
  });
  input.addEventListener('blur', () => finish(true));
  item.replaceChildren(input);
  input.focus();
  input.select();
}

/**
 * Deletes a conversation once the user confirms.
 * @param {{id: string, title: string}} conversation
 */
async function remove(conversation) {
  const confirmed = await bloom.confirm({
    title: 'Delete this conversation?',
    message:
      `“${conversation.title || 'New chat'}” and its messages are ` +
      'deleted for good.',
    confirmLabel: 'Delete',
    destructive: true,
  });
  if (!confirmed) return;
  try {
    await bloom.api.delete(`/conversations/${conversation.id}`);
  } catch {
    bloom.toast('Could not delete the conversation.', 'error');
    return;
  }
  state.conversations = state.conversations.filter(
    c => c.id !== conversation.id,
  );
  if (state.current === conversation.id) {
    bloom.navigate('/', {replace: true});
  } else {
    renderConversations();
  }
}

/**
 * Builds a message of the thread.
 * @param {string} role `user` or `assistant`.
 * @param {string} text
 * @param {boolean=} stopped
 * @return {{item: !HTMLElement, content: !HTMLElement}}
 */
function messageElement(role, text, stopped = false) {
  const item = el('li', `message ${role}`);
  const content = el('div', role === 'user' ? 'bubble' : 'markdown');
  if (role === 'user') {
    content.textContent = text;
  } else {
    renderMarkdown(text, content);
  }
  item.append(content);
  if (role === 'assistant') finishAnswer(item, text, stopped);
  return {item, content};
}

/**
 * Adds the actions under a written answer.
 * @param {!Element} item
 * @param {string} text
 * @param {boolean} stopped
 */
function finishAnswer(item, text, stopped) {
  item.classList.remove('pending', 'streaming');
  const actions = el('div', 'message-actions');
  const copy = iconButton('copy', 'Copy', () => copyFrom(copy, text));
  actions.append(copy);
  if (stopped) actions.append(el('span', 'muted stopped', 'Stopped'));
  item.append(actions);
}

/**
 * Shows why the model could not answer, under the question.
 * @param {{code: string, detail: string}} problem
 * @param {?function()} retry Offered as "Try again", if given.
 * @return {!HTMLElement}
 */
function noticeElement(problem, retry) {
  const [title, hint] = PROBLEMS[problem.code] ?? [
    'Chat could not answer.',
    problem.detail || 'Try again in a moment.',
  ];
  const notice = el('li', 'notice');
  notice.setAttribute('role', 'alert');
  notice.append(el('strong', '', title), el('p', 'muted', hint));
  const actions = el('div', 'notice-actions');
  if (retry) {
    const again = el('button', 'secondary', 'Try again');
    again.type = 'button';
    again.addEventListener('click', retry);
    actions.append(again);
  }
  if (MODEL_PROBLEMS.has(problem.code)) {
    const models = el('button', 'secondary', 'Open Models');
    models.type = 'button';
    models.addEventListener('click', () =>
      bloom.navigate('/models?tab=roles', {host: true}),
    );
    actions.append(models);
  }
  if (actions.childElementCount) notice.append(actions);
  return notice;
}

function showEmptyState() {
  const empty = !view.messages.children.length;
  view.empty.hidden = !empty;
  view.app.classList.toggle('is-empty', empty);
}

/**
 * Shows a conversation, or a new one when `id` is null.
 * @param {?string} id
 */
async function open(id) {
  state.current = id;
  renderConversations();
  showTitle();
  view.messages.replaceChildren();
  showEmptyState();
  if (!id) return;
  let messages;
  try {
    messages = await bloom.api.get(`/conversations/${id}/messages`);
  } catch (error) {
    if (state.current !== id) return;
    if (error.status === 404) {
      bloom.toast('That conversation no longer exists.');
      bloom.navigate('/', {replace: true});
    } else {
      view.messages.append(noticeElement({code: 'offline'}, () => open(id)));
    }
    return;
  }
  if (state.current !== id) return;
  view.messages.replaceChildren(
    ...messages.map(m => messageElement(m.role, m.content, m.stopped).item),
  );
  if (state.reply?.conversation === id) {
    view.messages.append(state.reply.question, state.reply.answer);
  }
  showEmptyState();
  scrollToEnd();
}

function updateSendButton() {
  const replying = state.reply !== null;
  view.send.replaceChildren(icon(replying ? 'stop' : 'send'));
  view.send.classList.toggle('stop', replying);
  view.send.setAttribute('aria-label', replying ? 'Stop' : 'Send');
  view.send.disabled = !replying && !view.input.value.trim();
}

function resizeInput() {
  view.input.style.height = 'auto';
  view.input.style.height = `${Math.min(view.input.scrollHeight, 200)}px`;
}

/** Renders the reply as it is written, once per frame at most. */
function scheduleRender() {
  const reply = state.reply;
  if (!reply || reply.frame) return;
  reply.frame = requestAnimationFrame(() => {
    reply.frame = 0;
    const pinned = pinnedToEnd();
    reply.answer.classList.replace('pending', 'streaming');
    renderMarkdown(reply.text, reply.content);
    if (pinned) scrollToEnd();
  });
}

/**
 * Reads server-sent events from a response.
 * @param {!Response} response
 * @yield {!Object} Each event's JSON data.
 */
async function* readEvents(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  for (;;) {
    const {value, done} = await reader.read();
    if (done) return;
    buffer += value;
    let end;
    while ((end = buffer.indexOf('\n\n')) >= 0) {
      const data = buffer
        .slice(0, end)
        .split('\n')
        .filter(line => line.startsWith('data:'))
        .map(line => line.slice(5).trimStart())
        .join('\n');
      buffer = buffer.slice(end + 2);
      if (data) yield JSON.parse(data);
    }
  }
}

/**
 * Sends a message and shows the reply as it streams in.
 * @param {string} text
 */
async function send(text) {
  if (state.reply) return;
  let id = state.current;
  if (!id) {
    try {
      const conversation = await bloom.api.post('/conversations');
      state.conversations.unshift(conversation);
      id = conversation.id;
    } catch {
      view.messages.append(noticeElement({code: 'offline'}, null));
      return;
    }
    state.current = id;
    bloom.navigate(`/c/${id}`);
    renderConversations();
    showTitle();
  }

  const question = messageElement('user', text).item;
  const answer = el('li', 'message assistant pending');
  const content = el('div', 'markdown');
  answer.append(content, el('span', 'typing', ''));
  const reply = {
    conversation: id,
    text: '',
    question,
    answer,
    content,
    frame: 0,
  };
  state.reply = reply;
  view.messages.append(question, answer);
  showEmptyState();
  updateSendButton();
  scrollToEnd();
  const slow = setTimeout(() => {
    if (!reply.text) {
      answer.querySelector('.typing').textContent =
        'Starting the model. The first answer takes a moment.';
    }
  }, 6000);

  let failure = null;
  let saved = false;
  try {
    const response = await bloom.fetch(`/conversations/${id}/messages`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({content: text}),
    });
    if (!response.ok) {
      failure = await response.json().catch(() => ({code: 'offline'}));
    } else {
      for await (const event of readEvents(response)) {
        if (event.type === 'delta') {
          reply.text += event.text;
          scheduleRender();
        } else if (event.type === 'error') {
          failure = event;
        } else if (event.type === 'done') {
          saved = true;
          const pinned = pinnedToEnd();
          cancelAnimationFrame(reply.frame);
          reply.frame = 0;
          if (event.message) {
            renderMarkdown(event.message.content, content);
            answer.querySelector('.typing').remove();
            finishAnswer(answer, event.message.content, event.message.stopped);
          } else {
            answer.remove();
          }
          if (pinned) scrollToEnd();
          state.reply = null;
          updateSendButton();
          const conversation = state.conversations.find(c => c.id === id);
          state.conversations = [
            conversation,
            ...state.conversations.filter(c => c.id !== id),
          ];
          renderConversations();
        } else if (event.type === 'title') {
          const conversation = state.conversations.find(c => c.id === id);
          if (conversation) conversation.title = event.title;
          renderConversations();
          if (state.current === id) showTitle();
        }
      }
    }
  } catch {
    failure = failure ?? {code: 'offline'};
  } finally {
    clearTimeout(slow);
    state.reply = null;
    updateSendButton();
  }

  if (saved && !failure) return;
  if (!saved && !reply.text.trim()) {
    // Nothing was saved: offer to send the same question again.
    answer.remove();
    const notice = noticeElement(failure ?? {code: 'offline'}, () => {
      question.remove();
      notice.remove();
      send(text);
    });
    view.messages.append(notice);
  } else if (!saved) {
    // The stream broke off: show what the server kept.
    if (state.current === id) await open(id);
    view.messages.append(
      noticeElement(failure ?? {code: 'engine_error'}, null),
    );
  } else {
    view.messages.append(noticeElement(failure, null));
  }
  if (state.current === id) scrollToEnd();
}

async function stop() {
  const reply = state.reply;
  if (!reply) return;
  view.send.disabled = true;
  try {
    await bloom.api.post(`/conversations/${reply.conversation}/stop`);
  } catch {
    bloom.toast('Could not stop the reply.', 'error');
  }
}

function openSidebar() {
  view.app.classList.add('sidebar-open');
}

function closeSidebar() {
  view.app.classList.remove('sidebar-open');
}

function newChat() {
  closeSidebar();
  bloom.navigate('/');
  view.input.focus();
}

document.getElementById('new-chat').prepend(icon('plus'));
document.getElementById('new-chat').addEventListener('click', newChat);
document.getElementById('new-chat-small').append(icon('plus'));
document.getElementById('new-chat-small').addEventListener('click', newChat);
document.getElementById('open-sidebar').append(icon('menu'));
document.getElementById('open-sidebar').addEventListener('click', openSidebar);
document.getElementById('close-sidebar').append(icon('close'));
document
  .getElementById('close-sidebar')
  .addEventListener('click', closeSidebar);
document.getElementById('scrim').addEventListener('click', closeSidebar);
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') closeSidebar();
});

// Code blocks are rebuilt as a reply streams, so their buttons delegate.
view.messages.addEventListener('click', event => {
  const button = event.target.closest('button[data-copy]');
  if (button) copyFrom(button, button.dataset.copy);
});

view.composer.addEventListener('submit', event => {
  event.preventDefault();
  if (state.reply) {
    stop();
    return;
  }
  const text = view.input.value.trim();
  if (!text) return;
  view.input.value = '';
  resizeInput();
  updateSendButton();
  send(text);
});
view.input.addEventListener('input', () => {
  resizeInput();
  updateSendButton();
});
view.input.addEventListener('keydown', event => {
  const submit =
    event.key === 'Enter' &&
    !event.shiftKey &&
    !event.isComposing &&
    !coarsePointer.matches;
  if (submit) {
    event.preventDefault();
    if (!state.reply) view.composer.requestSubmit();
  }
});

bloom.onRouteChange(route => {
  const id = conversationOf(route);
  if (id !== state.current) open(id);
});

view.greeting.textContent = `Hello, ${bloom.user.name.split(' ')[0]}`;
updateSendButton();
try {
  state.conversations = await bloom.api.get('/conversations');
} catch {
  bloom.toast('Could not load your conversations.', 'error');
}
await open(conversationOf(bloom.route));

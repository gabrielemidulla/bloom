import { useEffect, useRef, useState } from "react";
import { useFetcher } from "react-router";

import { api } from "~/api";
import type { Todo } from "~/api/generated";
import type { Route } from "./+types/todos";

export function meta() {
  return [{ title: "To-dos" }];
}

export async function clientLoader() {
  const { data } = await api.v1.listTodos();
  return data;
}

// Forms submit with the HTTP method of the matching API call.
export async function clientAction({ request }: Route.ClientActionArgs) {
  const form = await request.formData();
  const text = String(form.get("text"));
  const todo_id = Number(form.get("id"));
  switch (request.method) {
    case "POST":
      await api.v1.createTodo({ body: { text } });
      break;
    case "PUT":
      await api.v1.updateTodo({ path: { todo_id }, body: { text } });
      break;
    case "DELETE":
      await api.v1.deleteTodo({ path: { todo_id } });
      break;
  }
}

export default function Todos({ loaderData }: Route.ComponentProps) {
  return (
    <main>
      <h1>To-dos</h1>
      <NewTodo />
      <ul>
        {loaderData.map((todo) => (
          <TodoItem key={todo.id} todo={todo} />
        ))}
      </ul>
    </main>
  );
}

function NewTodo() {
  const fetcher = useFetcher();
  const form = useRef<HTMLFormElement>(null);

  // Clear the input once its value has been submitted.
  useEffect(() => {
    if (fetcher.state === "submitting") form.current?.reset();
  }, [fetcher.state]);

  return (
    <fetcher.Form method="post" ref={form} className="new-todo">
      <input name="text" placeholder="What needs doing?" required autoFocus />
      <button type="submit">Add</button>
    </fetcher.Form>
  );
}

function TodoItem({ todo }: { todo: Todo }) {
  const fetcher = useFetcher();
  const [editing, setEditing] = useState(false);

  if (editing) {
    return (
      <li>
        <fetcher.Form
          method="put"
          className="edit-todo"
          onSubmit={() => setEditing(false)}
        >
          <input type="hidden" name="id" value={todo.id} />
          <input name="text" defaultValue={todo.text} required autoFocus />
          <button type="submit">Save</button>
          <button type="button" onClick={() => setEditing(false)}>
            Cancel
          </button>
        </fetcher.Form>
      </li>
    );
  }

  return (
    <li>
      <span>{todo.text}</span>
      <button type="button" onClick={() => setEditing(true)}>
        Edit
      </button>
      <fetcher.Form method="delete">
        <input type="hidden" name="id" value={todo.id} />
        <button type="submit">Delete</button>
      </fetcher.Form>
    </li>
  );
}

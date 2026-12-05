import { client } from "./generated/client.gen";
import * as v1 from "./generated";

client.setConfig({ baseUrl: import.meta.env.VITE_API_URL || "" });

/** Typed API client, e.g. `await api.v1.listTodos()`. */
export const api = { v1 };

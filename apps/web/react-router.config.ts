import type { Config } from "@react-router/dev/config";

// SPA mode: `pnpm build` emits static files in build/client.
export default {
  ssr: false,
} satisfies Config;

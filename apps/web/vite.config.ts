import { reactRouter } from "@react-router/dev/vite";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  const { BACKEND_URL } = loadEnv(mode, process.cwd(), "");
  return {
    plugins: [reactRouter()],
    resolve: { tsconfigPaths: true },
    server: { proxy: BACKEND_URL ? { "/api": BACKEND_URL } : undefined },
  };
});

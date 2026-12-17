import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";

const sdk = fileURLToPath(new URL("../../packages/cosmo-sdk/src/", import.meta.url));
// The Cosmo backend the dev server talks to (same origin through the proxy, so no CORS in the browser).
const api = process.env.COSMO_API_URL ?? "http://127.0.0.1:8010";

export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  resolve: {
    alias: [
      { find: /^@cosmo\/sdk\/react$/, replacement: `${sdk}react.ts` },
      { find: /^@cosmo\/sdk$/, replacement: `${sdk}index.ts` },
    ],
    dedupe: ["react", "react-dom"],
  },
  server: {
    port: Number(process.env.COSMO_WORKSPACE_PORT ?? 1420),
    strictPort: true,
    host: "127.0.0.1",
    proxy: { "/api": { target: api, changeOrigin: false } },
  },
  envPrefix: ["VITE_", "TAURI_ENV_"],
  build: {
    target: "es2022",
    sourcemap: true,
    // index.html: the workspace screens; host.html: the desktop app's start screen while it hosts the full web UI
    rollupOptions: { input: { main: fileURLToPath(new URL("index.html", import.meta.url)), host: fileURLToPath(new URL("host.html", import.meta.url)) } },
  },
});

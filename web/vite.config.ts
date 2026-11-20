import { defineConfig } from "vite";

// Avoids pulling in @types/node just for one env lookup.
declare const process: { env: Record<string, string | undefined> };

// The FastAPI backend (or mock-server.mjs) listens here. Override with
// JOBBY_API=http://127.0.0.1:8123 npm run dev
const apiTarget = process.env.JOBBY_API ?? "http://127.0.0.1:8000";

const proxy = {
  "/api": { target: apiTarget, changeOrigin: false },
};

export default defineConfig({
  // Relative asset URLs: dist/index.html works when FastAPI serves it at "/".
  base: "./",
  esbuild: { jsx: "automatic" },
  server: { host: "127.0.0.1", port: 5173, proxy },
  preview: { host: "127.0.0.1", port: 4173, proxy },
  build: { outDir: "dist", emptyOutDir: true },
});

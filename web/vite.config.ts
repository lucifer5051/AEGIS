import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The bundle is served by the SAGE FastAPI process from web/dist.
// During development `npm run dev` proxies API calls to a running SAGE backend.
const backend = process.env.SAGE_API || "http://127.0.0.1:8765";

export default defineConfig({
  plugins: [react()],
  base: "/",
  build: {
    outDir: "dist",
    assetsDir: "assets",
    sourcemap: false,
    target: "es2020",
  },
  server: {
    host: "127.0.0.1",
    port: 5273,
    strictPort: false,
    proxy: {
      "/api": { target: backend, changeOrigin: true },
      "/ws": { target: backend, ws: true, changeOrigin: true },
    },
  },
  test: {
    dir: "..",
    environment: "jsdom",
    globals: true,
    setupFiles: ["./web/src/test/setup.ts"],
    include: ["web/src/**/*.test.{ts,tsx}"],
  },
});

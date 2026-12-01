import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const target = process.env.DPT_REPORT_TEST_API || "http://127.0.0.1:18091";

export default defineConfig({
  root,
  plugins: [react()],
  resolve: { alias: { app: path.join(root, "src/app") } },
  server: {
    host: "127.0.0.1",
    port: 15173,
    strictPort: true,
    proxy: {
      "/api": target,
      "/__fixtures__": target
    }
  }
});
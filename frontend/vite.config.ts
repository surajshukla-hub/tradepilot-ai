import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const target = process.env.TP_API ?? "http://localhost:8080";
export default defineConfig({
  plugins: [react()],
  build: { sourcemap: false },
  server: { host: "127.0.0.1", port: 5173, proxy: { "/api": target, "/health": target } },
});

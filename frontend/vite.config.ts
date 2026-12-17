import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    strictPort: true,
    proxy: {
      "/api/v1/":
        mode === "e2e"
          ? `http://127.0.0.1:${Number(process.env.TEST_API_PORT)}`
          : "http://127.0.0.1:8000",
    },
  },
}));

import { readdirSync } from "node:fs";
import { resolve } from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const root = resolve(import.meta.dirname, "showcase");

export default defineConfig({
  root,
  base: "./",
  plugins: [react()],
  build: {
    rolldownOptions: {
      input: readdirSync(root)
        .filter((file) => file.endsWith(".html"))
        .map((file) => resolve(root, file)),
    },
  },
});

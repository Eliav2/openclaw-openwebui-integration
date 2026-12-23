import { execFileSync } from "node:child_process";
import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";
export default defineConfig({
  define: { __STATUS_TEXT__: execFileSync("python3", ["status_text.py"], { encoding: "utf8" }).trim() },
  plugins: [svelte({ emitCss: false })],
  build: {
    target: "es2022",
    lib: {
      entry: "src/main.ts",
      formats: ["iife"],
      name: "ClawPreview",
      fileName: () => "claw.js",
    },
  },
});

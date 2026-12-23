// Separate entry. Never import the test fixture into the distributed library.
import { build } from "vite";
await build({
  build: {
    lib: {
      entry: "test/main.js",
      name: "DrawerTest",
      formats: ["iife"],
      fileName: () => "test.js",
    },
    outDir: "dist/test",
  },
});

import preact from "@preact/preset-vite";
import { defineConfig } from "vite";

// Ships as a single embeddable <script> (roadmap.md Sprint 6) -- IIFE, no
// code-splitting, one output file so a page only needs one <script> tag.
export default defineConfig({
  plugins: [preact()],
  build: {
    cssCodeSplit: false,
    rollupOptions: {
      output: {
        inlineDynamicImports: true,
      },
    },
    lib: {
      entry: "src/main.tsx",
      name: "ShabujGlobalWidget",
      formats: ["iife"],
      fileName: () => "widget.js",
    },
  },
});

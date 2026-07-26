import preact from "@preact/preset-vite";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";
import cssInjectedByJsPlugin from "vite-plugin-css-injected-by-js";

// Ships as a single embeddable <script> (roadmap.md Sprint 6) -- IIFE, no
// code-splitting, one output file so a page only needs one <script> tag.
// Tailwind's own Vite plugin would normally emit a separate .css file, which
// breaks that single-file guarantee -- cssInjectedByJsPlugin() inlines the
// compiled CSS into the JS bundle via a runtime <style> tag instead (same
// delivery shape main.tsx already uses for WIDGET_STYLES). Pinned to 4.0.1,
// NOT latest (5.x) -- 5.x requires vite>8, this project is on vite ^6.
export default defineConfig({
  plugins: [preact(), tailwindcss(), cssInjectedByJsPlugin()],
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

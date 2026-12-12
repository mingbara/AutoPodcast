import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

export default defineConfig({
  base: "./",
  plugins: [tailwindcss()],
  build: {
    outDir: "../backend/autopodcast/react_assets",
    emptyOutDir: true,
    // The Python server serves only these exact paths, not a directory tree.
    modulePreload: false,
    rolldownOptions: {
      output: {
        entryFileNames: "assets/index.js",
        assetFileNames: "assets/[name][extname]",
      },
    },
  },
});

import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

export default defineConfig({
  base: "./",
  plugins: [tailwindcss()],
  build: {
    outDir: "../../dist/reader",
    emptyOutDir: true,
    modulePreload: false,
    rolldownOptions: {
      input: "reader.html",
      output: {
        entryFileNames: "assets/reader.js",
        assetFileNames: "assets/reader[extname]",
      },
    },
  },
});

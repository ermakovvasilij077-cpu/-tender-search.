import { defineConfig } from "vite";

// base "./" — чтобы приложение работало из подпапки (например, на GitHub Pages).
export default defineConfig({
  base: "./",
  build: { target: "es2020", chunkSizeWarningLimit: 1500 },
});

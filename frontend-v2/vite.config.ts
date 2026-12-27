import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

const root = fileURLToPath(new URL(".", import.meta.url));

export default defineConfig({
  plugins: [react(), tailwindcss()],
  clearScreen: false,
  server: {
    port: 5174,
    strictPort: true,
  },
  build: {
    target: "chrome105",
    rollupOptions: {
      input: {
        main: resolve(root, "index.html"),
        atelier: resolve(root, "atelier.html"),
        apple: resolve(root, "apple.html"),
        "apple-static": resolve(root, "apple-static.html"),
      },
    },
  },
});

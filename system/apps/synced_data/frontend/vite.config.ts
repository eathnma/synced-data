import { defineConfig } from "vite";
import tailwindcss from "@tailwindcss/vite";
import path from "path";

// The Synced data page: one script and one stylesheet with fixed names, written where the app's server serves them
// (src/synced_data/assets/app.js and app.css). Its packages come from the workspace's shared node_modules
// (system/node_modules), as the other frontends' do. Rebuild with `npm run build` from this folder.
export default defineConfig({
  plugins: [tailwindcss()],
  root: __dirname,
  resolve: {
    alias: {
      // The Imbue Studio embed contract, resolved as Files resolves it (its vite.config.ts).
      "@minds/embed-contract": path.resolve(
        __dirname,
        "../../../vendor/mngr-assets/apps/minds/imbue/minds/desktop_client/static/embed_contract.js",
      ),
    },
  },
  build: {
    // Beside the page (index.html), which is the server's and is kept: only app.js and app.css are written.
    outDir: path.resolve(__dirname, "../src/synced_data/assets"),
    emptyOutDir: false,
    assetsDir: "",
    cssCodeSplit: false,
    rollupOptions: {
      input: path.resolve(__dirname, "src/main.ts"),
      output: { entryFileNames: "app.js", assetFileNames: "app.[ext]", format: "es" },
    },
  },
});

import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";
import { dirname, resolve } from "node:path";
const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "../../frontend");
const require = createRequire(import.meta.url);
const vite = await import(pathToFileURL(require.resolve("vite", { paths: [frontendRoot] })));
const react = await import(pathToFileURL(require.resolve("@vitejs/plugin-react", { paths: [frontendRoot] })));
const tailwind = await import(pathToFileURL(require.resolve("@tailwindcss/vite", { paths: [frontendRoot] })));
export default vite.defineConfig({
  root: frontendRoot, plugins: [react.default(), tailwind.default()],
  optimizeDeps: { exclude: ["@bokuweb/zstd-wasm"], esbuildOptions: { target: "es2020" } },
  server: { host: "127.0.0.1", port: 5173, strictPort: true,
    proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
             "/ws": { target: "ws://127.0.0.1:8000", ws: true, changeOrigin: true } } }
});

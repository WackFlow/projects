import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const spaceMode = mode === "space";
  const apiBase = (process.env.VITE_API_BASE_URL || "https://easycontur.cloud-ip.cc").replace(
    /\/+$/,
    "",
  );
  return {
    plugins: [react()],
    base: spaceMode ? "./" : "/",
    define: spaceMode
      ? { "import.meta.env.VITE_API_BASE_URL": JSON.stringify(apiBase) }
      : {},
    server: {
      host: "127.0.0.1",
      port: 5173,
      proxy: {
        "/api": "http://127.0.0.1:8000",
        "/health": "http://127.0.0.1:8000",
      },
    },
    build: {
      outDir: spaceMode ? "dist-space" : "dist",
      sourcemap: false,
    },
  };
});

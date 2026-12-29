import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { CONTENT_SECURITY_POLICY } from "./src/security/csp";

// The product is static files served by nginx with the same headers (ADR 0031, step 18).
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": new URL("./src", import.meta.url).pathname } },
  build: {
    target: "es2023",
    outDir: "dist",
    sourcemap: false,
    modulePreload: { polyfill: false },
    assetsInlineLimit: 0, // never data: URLs; every asset is a same-origin file
  },
  server: {
    // Development only: the API on its loopback port (ADR 0037).
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
  preview: {
    headers: { "Content-Security-Policy": CONTENT_SECURITY_POLICY },
  },
});

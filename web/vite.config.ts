/// <reference types="vitest/config" />
import { defineConfig, loadEnv, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { CSP } from "./csp.ts";

// The page's CSP (csp.ts) as a meta tag in the built page, so a local preview
// runs under the rules the edge sends as a header.
function cspMeta(): Plugin {
  return {
    name: "csp-meta",
    apply: "build", // dev mode's React Refresh needs an inline script
    transformIndexHtml: () => [
      { tag: "meta", attrs: { "http-equiv": "Content-Security-Policy", content: CSP }, injectTo: "head-prepend" },
    ],
  };
}

// Local runs only: SENTINELOPS_API_ORIGIN (the site's https origin, never
// committed) sends /api/* there, so `npm run dev` and `npm run preview` read the
// live API same-origin, as the deployed page does. Reads only: any other method
// is a 404 here, so a local page can't start a real break. Unset, /api/* is a 404.
export default defineConfig(({ mode }) => {
  // Terraform's site_url ends in "/"; the edge answers "//api/..." 404.
  const api = loadEnv(mode, ".", "SENTINELOPS_").SENTINELOPS_API_ORIGIN?.replace(/\/+$/, "");
  const proxy = api
    ? {
        "/api": {
          target: api,
          changeOrigin: true,
          secure: true,
          bypass: (req: { method?: string }) => (req.method === "GET" || req.method === "HEAD" ? undefined : false),
        },
      }
    : undefined;
  return {
    plugins: [react(), tailwindcss(), cspMeta()],
    server: { proxy },
    preview: { proxy },
    test: {
      environment: "jsdom",
      include: ["src/**/*.test.{ts,tsx}"],
    },
    build: {
      assetsInlineLimit: 0, // no data: URIs, which img-src 'self' refuses
      modulePreload: { polyfill: false },
    },
  };
});

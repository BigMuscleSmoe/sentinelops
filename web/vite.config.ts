import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { CSP } from "./csp";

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

export default defineConfig({
  plugins: [react(), tailwindcss(), cspMeta()],
  build: {
    assetsInlineLimit: 0, // no data: URIs, which img-src 'self' refuses
    modulePreload: { polyfill: false },
  },
});

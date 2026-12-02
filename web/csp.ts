// The page's Content-Security-Policy. Deployed, a viewer-response CloudFront
// Function (edge/viewer-response.js) sends it as a header, with
// frame-ancestors 'none' added (a meta tag can't carry that directive),
// beside nosniff, Referrer-Policy, X-Frame-Options DENY, and HSTS (custom
// response headers policies need the Business plan); edge/edge.test.mjs keeps
// the function's copy equal to this one. The built page carries it as a meta
// tag too (vite.config.ts), so a local preview runs under the same rules.
// Trusted Types make any string written to an HTML sink throw, so text can't
// become markup anywhere on the page.
export const CSP = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self'",
  "connect-src 'self'",
  "base-uri 'none'",
  "form-action 'none'",
  "object-src 'none'",
  "require-trusted-types-for 'script'",
  "trusted-types 'none'",
].join("; ");

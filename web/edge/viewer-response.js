// The site's viewer-response CloudFront Function (runtime cloudfront-js-2.0),
// on every cache behavior of its distribution (infra/site.tf): the security
// headers on every response under 400 from the cache, the bucket, or a
// function, set over any the origin sent. CloudFront doesn't run it on an
// origin's 400 or above, so the demo's two functions set the same five on
// every answer themselves (demo/sentinelops_demo/contract.py; a test keeps
// them equal). Custom response headers policies need the
// Business plan, and the managed SecurityHeadersPolicy has no CSP and sends
// X-Frame-Options SAMEORIGIN (BUILD_PLAN.md, Phase 5, evening 1, (a)).
//
// The CSP is web/csp.ts's, which the built page also carries as a meta tag,
// plus frame-ancestors 'none', which a meta tag can't carry. The same headers
// go on the viewer-request function's own 400, 404, and 405 (a test keeps the
// two lists equal). ASCII only; tested in edge.test.mjs.

var SECURITY = {
  'content-security-policy':
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; " +
    "base-uri 'none'; form-action 'none'; object-src 'none'; require-trusted-types-for 'script'; " +
    "trusted-types 'none'; frame-ancestors 'none'",
  'x-content-type-options': 'nosniff',
  'x-frame-options': 'DENY',
  'referrer-policy': 'no-referrer',
  'strict-transport-security': 'max-age=31536000',
};

function handler(event) {
  var response = event.response;
  for (var name in SECURITY) {
    response.headers[name] = { value: SECURITY[name] };
  }
  return response;
}

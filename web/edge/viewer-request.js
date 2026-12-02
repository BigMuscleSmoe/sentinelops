// The site's viewer-request CloudFront Function (runtime cloudfront-js-2.0),
// on every cache behavior of its distribution (infra/site.tf): the edge rules
// of web/src/api/contract.ts, before any cache, bucket, or function.
//
// - A path the site doesn't serve is 404, and a method it doesn't serve on
//   that path 405, each with an ErrorBody, the cache time the read function
//   gives its own (15 s), and the security headers (the viewer-response
//   function doesn't run on a response made here).
// - The query string and cookies are dropped on every path, so they reach no
//   cache key, bucket, or function.
// - x-sentinelops-viewer is set to the viewer's address (event.viewer.ip) on
//   every request passed on, replacing any value the client sent. The break
//   function counts visitors by it and reads no other address header
//   (BUILD_PLAN.md, "Phase 5, evening 5: additions decided before it").
// - POST /api/break must carry its body's SHA-256 (x-amz-content-sha256, hex),
//   which OAC needs to sign it for the function URL; without one it's 400
//   here. The break function checks the type, the size, and the body.
//
// ASCII only, and the forms the 2.0 runtime takes (var, function, RegExp).
// Tested in edge.test.mjs, against the same events CloudFront sends.

var GET = ['GET', 'HEAD'];
var POST = ['POST'];
// An incident's ID (contract.ts, INCIDENT_ID): no other string reaches the
// read function's cache, so a made-up ID can't miss the cache at will.
var INCIDENT = /^\/api\/incidents\/checkout-api-[0-9]{8}T[0-9]{6}Z$/;
// Vite's hashed build files, assets/<name>-<hash>.<ext>.
var ASSET = /^\/assets\/[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+$/;
// The files the build copies to the site's root (web/index.html, web/public/),
// but review.html: the mockup's local review page, whose iframes and inline
// script the site's own headers refuse. It isn't synced either.
var ROOT = { '/': 1, '/index.html': 1, '/favicon.svg': 1 };
var SHA256 = /^[0-9a-f]{64}$/;

// The same as viewer-response.js's (a test keeps them equal); the CSP is
// web/csp.ts's, plus frame-ancestors, which a meta tag can't carry.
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
var STATUS = { 400: 'Bad Request', 404: 'Not Found', 405: 'Method Not Allowed' };

function methods(uri) {
  if (ROOT[uri] === 1 || ASSET.test(uri)) return GET;
  if (uri === '/api/live' || uri === '/api/incidents' || INCIDENT.test(uri)) return GET;
  if (uri === '/api/break') return POST;
  return null;
}

function refuse(status, error, cache, allow) {
  var headers = {
    'content-type': { value: 'application/json' },
    'cache-control': { value: cache },
  };
  for (var name in SECURITY) {
    headers[name] = { value: SECURITY[name] };
  }
  if (allow) {
    headers['allow'] = { value: allow.join(', ') };
  }
  return {
    statusCode: status,
    statusDescription: STATUS[status],
    headers: headers,
    body: { encoding: 'text', data: '{"error":"' + error + '"}' },
  };
}

function handler(event) {
  var request = event.request;
  var allowed = methods(request.uri);
  if (allowed === null) {
    return refuse(404, 'not_found', 'max-age=15');
  }
  if (allowed.indexOf(request.method) === -1) {
    return refuse(405, 'method', 'max-age=15', allowed);
  }
  if (allowed === POST) {
    var sha = request.headers['x-amz-content-sha256'];
    if (!sha || !SHA256.test(sha.value)) {
      return refuse(400, 'invalid', 'no-store');
    }
  }
  request.querystring = {};
  request.cookies = {};
  request.headers['x-sentinelops-viewer'] = { value: event.viewer.ip };
  return request;
}

// The site's two CloudFront Functions, run as CloudFront runs them: each file
// loaded as a script, its handler called with the events CloudFront sends
// (CloudFront Developer Guide, "CloudFront Functions event structure"). Node's
// own test runner, so no dependency: `npm run test:edge`.
//
// What it pins: the edge rules of src/api/contract.ts, and the user's
// evening 5 addition (BUILD_PLAN.md): x-sentinelops-viewer is always the
// viewer's address, whatever the client sent, on every path and method passed
// on; and the security headers on every response, the CSP equal to csp.ts's.

import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

import { CSP } from "../csp.ts";

// A file as CloudFront runs it; with a domain, as infra/site.tf writes it in
// (its SITE_DOMAIN line, replaced).
function load(name, domain = "") {
  const context = vm.createContext({});
  const source = readFileSync(new URL(name, import.meta.url), "utf8");
  const line = "var SITE_DOMAIN = '';";
  const code = domain === "" ? source : source.replace(line, `var SITE_DOMAIN = '${domain}';`);
  vm.runInContext(code, context, { filename: name });
  // A plain copy: objects made in the context have its own prototypes.
  return (event) => JSON.parse(JSON.stringify(context.handler(event)));
}

const viewerRequest = load("viewer-request.js");
const viewerResponse = load("viewer-response.js");
const REAL = "203.0.113.9";
const FORGED = "198.51.100.77";
const SHA = "a".repeat(64);

function request(method, uri, { headers = {}, querystring = {}, cookies = {}, ip = REAL } = {}) {
  return {
    version: "1.0",
    context: { distributionDomainName: "d111111abcdef8.cloudfront.net", eventType: "viewer-request" },
    viewer: { ip },
    request: { method, uri, querystring, headers, cookies },
  };
}

// Every path the site serves, and what it's served for.
const SERVED = [
  ["/", "GET"],
  ["/index.html", "GET"],
  ["/favicon.svg", "GET"],
  ["/assets/index-B1x2Y3z4.js", "GET"],
  ["/assets/index-C9d8E7f6.css", "GET"],
  ["/api/live", "GET"],
  ["/api/incidents", "GET"],
  ["/api/incidents/checkout-api-20261126T183624Z", "GET"],
  ["/api/break", "POST"],
];
const METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"];
const SECURITY = {
  "content-security-policy": `${CSP}; frame-ancestors 'none'`,
  "x-content-type-options": "nosniff",
  "x-frame-options": "DENY",
  "referrer-policy": "no-referrer",
  "strict-transport-security": "max-age=31536000",
};

function passed(method, uri) {
  const headers = method === "POST" ? { "x-amz-content-sha256": { value: SHA } } : {};
  return viewerRequest(request(method, uri, { headers }));
}

function securityHeaders(headers) {
  return Object.fromEntries(Object.keys(SECURITY).map((name) => [name, headers[name]?.value]));
}

test("every served path and method is passed on, with the viewer's address set", () => {
  for (const [uri, method] of SERVED) {
    const methods = method === "GET" ? ["GET", "HEAD"] : [method];
    for (const m of methods) {
      const out = passed(m, uri);
      assert.equal(out.statusCode, undefined, `${m} ${uri}`);
      assert.equal(out.uri, uri);
      assert.equal(out.method, m);
      assert.deepEqual(out.headers["x-sentinelops-viewer"], { value: REAL }, `${m} ${uri}`);
    }
  }
});

test("a client's own x-sentinelops-viewer is replaced, never kept or appended to, on every path and method", () => {
  const forged = {
    "x-sentinelops-viewer": { value: FORGED, multiValue: [{ value: FORGED }, { value: "192.0.2.1" }] },
    "cloudfront-viewer-address": { value: `${FORGED}:443` },
    "x-forwarded-for": { value: FORGED },
    "x-amz-content-sha256": { value: SHA },
  };
  for (const [uri, method] of SERVED) {
    for (const m of method === "GET" ? ["GET", "HEAD"] : [method]) {
      const out = viewerRequest(request(m, uri, { headers: structuredClone(forged) }));
      assert.deepEqual(out.headers["x-sentinelops-viewer"], { value: REAL }, `${m} ${uri}`);
      assert.ok(!JSON.stringify(out.headers["x-sentinelops-viewer"]).includes(FORGED));
    }
  }
  // IPv6 as CloudFront gives it, whole: the break function counts it by its /64.
  const v6 = viewerRequest(request("GET", "/api/live", { ip: "2001:db8::7", headers: { "x-sentinelops-viewer": { value: FORGED } } }));
  assert.deepEqual(v6.headers["x-sentinelops-viewer"], { value: "2001:db8::7" });
});

test("a path the site doesn't serve is 404, on every method, before any origin", () => {
  const unknown = [
    "/api",
    "/api/",
    "/api/live/",
    "/api/LIVE",
    "/api/incidents/",
    "/api/incidents/checkout-api-2026",
    "/api/incidents/checkout-api-20261126T183624Z/trace",
    "/api/incidents/../live",
    "/api/break/",
    "/api/breaks",
    "/assets/",
    "/assets/../index.html",
    "/assets/a/b.js",
    "/index.htm",
    "/.env",
    "/robots.txt",
    "//api/live",
  ];
  for (const uri of unknown) {
    for (const method of METHODS) {
      const out = viewerRequest(request(method, uri));
      assert.equal(out.statusCode, 404, `${method} ${uri}`);
      assert.equal(out.body.data, '{"error":"not_found"}');
      assert.equal(out.headers["cache-control"].value, "max-age=15");
      assert.equal(out.headers["content-type"].value, "application/json");
      assert.deepEqual(securityHeaders(out.headers), SECURITY);
    }
  }
});

test("a method the path isn't served for is 405, naming the ones it is", () => {
  for (const [uri, method] of SERVED) {
    const allowed = method === "GET" ? ["GET", "HEAD"] : ["POST"];
    for (const m of METHODS.filter((x) => !allowed.includes(x))) {
      const out = viewerRequest(request(m, uri, { headers: { "x-amz-content-sha256": { value: SHA } } }));
      assert.equal(out.statusCode, 405, `${m} ${uri}`);
      assert.equal(out.body.data, '{"error":"method"}');
      assert.equal(out.headers.allow.value, allowed.join(", "));
      assert.deepEqual(securityHeaders(out.headers), SECURITY);
    }
  }
});

test("a break without its body's SHA-256, as OAC needs it, is 400 at the edge", () => {
  for (const sha of [undefined, "", "A".repeat(64), "a".repeat(63), "a".repeat(65), "UNSIGNED-PAYLOAD", `${"a".repeat(63)}g`]) {
    const headers = sha === undefined ? {} : { "x-amz-content-sha256": { value: sha } };
    const out = viewerRequest(request("POST", "/api/break", { headers }));
    assert.equal(out.statusCode, 400, String(sha));
    assert.equal(out.body.data, '{"error":"invalid"}');
    assert.equal(out.headers["cache-control"].value, "no-store");
    assert.deepEqual(securityHeaders(out.headers), SECURITY);
  }
  const ok = viewerRequest(request("POST", "/api/break", { headers: { "x-amz-content-sha256": { value: SHA }, "content-type": { value: "application/json" } } }));
  assert.equal(ok.statusCode, undefined);
  assert.deepEqual(ok.headers["x-amz-content-sha256"], { value: SHA });
  assert.deepEqual(ok.headers["content-type"], { value: "application/json" });
});

test("the query string and cookies are dropped on every path passed on", () => {
  for (const [uri, method] of SERVED) {
    const out = viewerRequest(
      request(method, uri, {
        headers: method === "POST" ? { "x-amz-content-sha256": { value: SHA } } : {},
        querystring: { v: { value: "1" }, "<script>": { value: "x", multiValue: [{ value: "x" }] } },
        cookies: { session: { value: "abc" } },
      }),
    );
    assert.deepEqual(out.querystring, {}, uri);
    assert.deepEqual(out.cookies, {}, uri);
  }
});

test("no refusal repeats anything from the request", () => {
  const hostile = "<img src=x onerror=alert(1)>";
  const out = viewerRequest(request("DELETE", `/api/${encodeURIComponent(hostile)}`, { headers: { "user-agent": { value: hostile } } }));
  assert.equal(out.statusCode, 404);
  assert.ok(!JSON.stringify(out).includes("onerror"));
});

test("every response gets the security headers, over any the origin sent; nothing else changes", () => {
  const event = {
    version: "1.0",
    context: { eventType: "viewer-response" },
    viewer: { ip: REAL },
    request: { method: "GET", uri: "/api/live", querystring: {}, headers: {}, cookies: {} },
    response: {
      statusCode: 200,
      statusDescription: "OK",
      headers: {
        "content-type": { value: "application/json" },
        "cache-control": { value: "max-age=2" },
        "x-frame-options": { value: "SAMEORIGIN" },
        "content-security-policy": { value: "default-src *" },
      },
      cookies: {},
    },
  };
  const out = viewerResponse(event);
  assert.deepEqual(securityHeaders(out.headers), SECURITY);
  assert.equal(out.statusCode, 200);
  assert.equal(out.headers["cache-control"].value, "max-age=2");
  assert.equal(out.headers["content-type"].value, "application/json");
});

test("both functions send the same headers, the CSP csp.ts's with frame-ancestors added", () => {
  const made = viewerRequest(request("GET", "/nope"));
  const relayed = viewerResponse({ response: { statusCode: 200, headers: {} } });
  assert.deepEqual(securityHeaders(made.headers), securityHeaders(relayed.headers));
  assert.equal(relayed.headers["content-security-policy"].value, `${CSP}; frame-ancestors 'none'`);
});

test("the incident pattern is the contract's, and every file the build copies to the root is served", () => {
  const contract = readFileSync(new URL("../src/api/contract.ts", import.meta.url), "utf8");
  const id = contract.match(/export const INCIDENT_ID = \/\^(.+)\$\/;/)[1];
  const fn = readFileSync(new URL("viewer-request.js", import.meta.url), "utf8");
  assert.ok(fn.includes(`var INCIDENT = /^\\/api\\/incidents\\/${id}$/;`), id);
  const files = readdirSync(new URL("../public/", import.meta.url));
  for (const uri of ["/", "/index.html", ...files.map((f) => `/${f}`)]) {
    assert.equal(passed("GET", uri).statusCode, undefined, uri);
  }
});

test("the functions are ASCII, and small enough for CloudFront (10 KB each)", () => {
  for (const name of ["viewer-request.js", "viewer-response.js"]) {
    const bytes = readFileSync(new URL(name, import.meta.url));
    assert.ok(bytes.length < 10 * 1024, name);
    assert.ok(bytes.every((b) => b < 128), `${name} holds a non-ASCII byte`);
  }
});

// Phase 6: the site's own domain, the sentinelops subdomain of the registered
// one, written into SITE_DOMAIN by infra/site.tf.
const DOMAIN = "sentinelops.example.org";
const DEFAULT_HOST = "d111111abcdef8.cloudfront.net";
const onDomain = load("viewer-request.js", DOMAIN);

function at(host, method, uri, options = {}) {
  const event = request(method, uri, options);
  if (host !== null) event.request.headers.host = { value: host };
  return event;
}

test("the file holds exactly one SITE_DOMAIN line, empty, for infra/site.tf to replace", () => {
  const source = readFileSync(new URL("viewer-request.js", import.meta.url), "utf8");
  assert.equal(source.split("var SITE_DOMAIN = '';").length, 2);
  assert.equal(source.split("SITE_DOMAIN =").length, 2);
});

test("with no domain, a page asked for by the distribution's name is served, not moved", () => {
  for (const uri of Object.keys({ "/": 1, "/index.html": 1, "/favicon.svg": 1 })) {
    for (const method of ["GET", "HEAD"]) {
      const out = viewerRequest(at(DEFAULT_HOST, method, uri));
      assert.equal(out.uri, uri);
      assert.equal(out.statusCode, undefined);
    }
  }
});

test("with a domain, a page asked for by any other name is moved there, 301, path kept, query dropped", () => {
  for (const uri of ["/", "/index.html", "/favicon.svg"]) {
    for (const method of ["GET", "HEAD"]) {
      for (const host of [DEFAULT_HOST, "example.org", "www." + DOMAIN, "SENTINELOPS.example.org"]) {
        const out = onDomain(at(host, method, uri, { querystring: { q: { value: "1" } } }));
        assert.equal(out.statusCode, 301, `${method} ${host}${uri}`);
        assert.equal(out.statusDescription, "Moved Permanently");
        assert.equal(out.headers.location.value, `https://${DOMAIN}${uri}`);
        assert.equal(out.headers["cache-control"].value, "max-age=3600");
        assert.equal(out.body, undefined);
      }
    }
  }
});

test("the 301 carries the security headers, as every response made at the edge does", () => {
  const out = onDomain(at(DEFAULT_HOST, "GET", "/"));
  const csp = out.headers["content-security-policy"].value;
  assert.ok(csp.startsWith("default-src 'none';") && csp.endsWith("frame-ancestors 'none'"));
  assert.equal(out.headers["x-content-type-options"].value, "nosniff");
  assert.equal(out.headers["x-frame-options"].value, "DENY");
  assert.equal(out.headers["referrer-policy"].value, "no-referrer");
  assert.equal(out.headers["strict-transport-security"].value, "max-age=31536000");
});

test("with a domain, a page asked for by the domain is served, with the viewer's address set", () => {
  for (const uri of ["/", "/index.html", "/favicon.svg"]) {
    const out = onDomain(at(DOMAIN, "GET", uri));
    assert.equal(out.uri, uri);
    assert.equal(out.headers["x-sentinelops-viewer"].value, REAL);
  }
});

test("with a domain, the API and the assets still answer on the distribution's name", () => {
  for (const uri of ["/api/live", "/api/incidents", "/api/incidents/checkout-api-20261126T204512Z", "/assets/index-AbC123.js"]) {
    const out = onDomain(at(DEFAULT_HOST, "GET", uri));
    assert.equal(out.uri, uri, uri);
  }
  const post = onDomain(at(DEFAULT_HOST, "POST", "/api/break", { headers: { "x-amz-content-sha256": { value: SHA } } }));
  assert.equal(post.uri, "/api/break");
});

test("with a domain, 404 and 405 come before any move, and no host header moves nothing", () => {
  assert.equal(onDomain(at(DEFAULT_HOST, "GET", "/nothing")).statusCode, 404);
  assert.equal(onDomain(at(DEFAULT_HOST, "GET", "//evil.example/")).statusCode, 404);
  assert.equal(onDomain(at(DEFAULT_HOST, "DELETE", "/")).statusCode, 405);
  assert.equal(onDomain(at(DEFAULT_HOST, "POST", "/index.html")).statusCode, 405);
  assert.equal(onDomain(at(null, "GET", "/")).uri, "/");
});

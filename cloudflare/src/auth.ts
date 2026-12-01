// Cloudflare Access JWT verification (Cf-Access-Jwt-Assertion).
// Verifies RS256 against the team's `camps/common` JWKs; AUD must match.
// Dev mode: when CF_ACCESS_TEAM is unset, requests pass through (warn once).

import type { Context } from "hono";
import type { Env } from "./env";
type Jwk = Record<string, unknown> & JsonWebKey;

interface CachedJwks {
  keys: Jwk[];
  fetchedAt: number;
}

const JWKS_TTL_MS = 60 * 60 * 1000;
let jwksCache: CachedJwks | null = null;
let warnedDevMode = false;

/** Test hook: lets tests stub the outbound certs fetch. */
export const testHooks = { fetchImpl: (...args: Parameters<typeof fetch>) => fetch(...args) };

/** Test hook: forget cached JWKs. */
export function resetJwksCacheForTests(): void {
  jwksCache = null;
}

function b64urlJson(part: string): Record<string, unknown> {
  const b64 = part.replaceAll("-", "+").replaceAll("_", "/");
  const padded = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
  const bytes = atob(padded);
  // atob yields latin1; decode as UTF-8
  const buf = Uint8Array.from(bytes, (ch) => ch.charCodeAt(0));
  return JSON.parse(new TextDecoder().decode(buf));
}

async function fetchJwks(team: string): Promise<Jwk[]> {
  if (jwksCache && Date.now() - jwksCache.fetchedAt < JWKS_TTL_MS) return jwksCache.keys;
  const res = await testHooks.fetchImpl(`https://${team}/cdn-cgi/access/certs`);
  if (!res.ok) throw new Error(`failed to fetch Access certs (HTTP ${res.status})`);
  const doc = (await res.json()) as { keys?: Jwk[] };
  const keys = doc.keys ?? [];
  jwksCache = { keys, fetchedAt: Date.now() };
  return keys;
}

/** Verify the Access JWT. Returns null when OK, otherwise a failure reason. */
export async function verifyAccess(c: {
  env: { CF_ACCESS_TEAM?: string; CF_ACCESS_AUD?: string };
  req: { header(name: string): string | undefined };
}): Promise<string | null> {
  const team = c.env.CF_ACCESS_TEAM;
  if (!team) {
    if (!warnedDevMode) {
      warnedDevMode = true;
      console.warn(
        "CF_ACCESS_TEAM is unset — Cloudflare Access verification disabled (dev mode). " +
          "Do not run production without it."
      );
    }
    return null;
  }
  const token = c.req.header("Cf-Access-Jwt-Assertion");
  if (!token) return "missing Cf-Access-Jwt-Assertion header";
  let header: Record<string, unknown>;
  let payload: Record<string, unknown>;
  try {
    const parts = token.split(".");
    if (parts.length !== 3) return "malformed access token";
    header = b64urlJson(parts[0]);
    payload = b64urlJson(parts[1]);
  } catch {
    return "malformed access token";
  }
  const kid = (header as { kid?: unknown }).kid;
  if (typeof kid !== "string") return "access token has no kid";
  let keys: Jwk[];
  try {
    keys = await fetchJwks(team);
  } catch (e) {
    console.error("access certs fetch failed", e);
    return "unable to fetch Access certs";
  }
  const jwk = keys.find((k) => k.kid === kid);
  if (!jwk) return "unknown token key id (kid)";
  const cryptoKey = await crypto.subtle.importKey(
    "jwk",
    jwk,
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
    false,
    ["verify"]
  );
  const parts = token.split(".");
  const signed = new TextEncoder().encode(`${parts[0]}.${parts[1]}`);
  const sig = Uint8Array.from(atob(parts[2].replaceAll("-", "+").replaceAll("_", "/") +
    "=".repeat((4 - (parts[2].length % 4)) % 4)), (ch) => ch.charCodeAt(0));
  const ok = await crypto.subtle.verify("RSASSA-PKCS1-v1_5", cryptoKey, sig, signed);
  if (!ok) return "invalid token signature";
  const aud = c.env.CF_ACCESS_AUD;
  if (aud && payload.aud !== aud) return "token AUD mismatch";
  if (typeof payload.exp === "number" && payload.exp * 1000 < Date.now()) return "token expired";
  return null;
}

/** 401 response carrying the failure reason. */
export function unauthorized(c: Context<{ Bindings: Env }>, reason: string): Response {
  return c.json({ detail: reason }, 401);
}

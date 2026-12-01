// At-rest encryption (port of backend/app/core/crypto.py to WebCrypto).
// AES-GCM 256 with a key derived as SHA-256(SECRET_KEY). Ciphertext is a
// base64 string encoding {"iv": <b64>, "ct": <b64>}.

import type { Env } from "./env";

const encoder = new TextEncoder();
const decoder = new TextDecoder();

let cachedKey: { secret: string; key: CryptoKey } | null = null;

function assertSecretKey(env: Env): string {
  const secret = env.SECRET_KEY;
  if (!secret || typeof secret !== "string" || secret.length < 16 ||
      /dev-secret-key/i.test(secret) || /^secret-?key$/i.test(secret)) {
    throw new Error(
      "SECRET_KEY is missing or looks like a dev placeholder — encryption at rest is mandatory, " +
      "no plaintext fallback. Set it with `wrangler secret put SECRET_KEY`.");
  }
  return secret;
}

async function getKey(env: Env): Promise<CryptoKey> {
  const secret = assertSecretKey(env);
  if (cachedKey && cachedKey.secret === secret) return cachedKey.key;
  const digest = await crypto.subtle.digest("SHA-256", encoder.encode(secret));
  const key = await crypto.subtle.importKey("raw", digest, { name: "AES-GCM" }, false, [
    "encrypt",
    "decrypt",
  ]);
  cachedKey = { secret, key };
  return key;
}

export function b64encode(bytes: Uint8Array): string {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s);
}

export function b64decode(text: string): Uint8Array {
  const s = atob(text);
  const out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}

function b64urlToB64(text: string): string {
  return text.replaceAll("-", "+").replaceAll("_", "/");
}

/** Encrypt text -> base64(JSON {iv, ct}). Throws if SECRET_KEY is not real. */
export async function encrypt(env: Env, text: string): Promise<string> {
  const key = await getKey(env);
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const ct = new Uint8Array(
    await crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, encoder.encode(text))
  );
  return b64encode(encoder.encode(JSON.stringify({ iv: b64encode(iv), ct: b64encode(ct) })));
}

/** Decrypt an {iv, ct} token; passthrough (never raises) for anything that is
 * not a valid token under the current key (mixed deployments keep working). */
export async function decrypt(env: Env, token: string): Promise<string> {
  if (!token) return token;
  const key = await getKey(env);
  try {
    const doc = JSON.parse(decoder.decode(b64decode(b64urlToB64(token))));
    const iv = b64decode(doc.iv);
    const ct = b64decode(doc.ct);
    const plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv }, key, ct);
    return decoder.decode(plain);
  } catch {
    return token;
  }
}

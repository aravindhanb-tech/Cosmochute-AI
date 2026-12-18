// PKCE (RFC 7636) with S256, on the Web Crypto API available in browsers, Tauri webviews and Node 20+.

const VERIFIER_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~";

function webCrypto(): Crypto {
  const c = globalThis.crypto;
  if (!c?.subtle || !c.getRandomValues) throw new Error("Web Crypto is not available in this runtime.");
  return c;
}

export function base64url(bytes: Uint8Array): string {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** A random string from the unreserved set, unbiased (rejection sampling). */
export function randomString(length = 64): string {
  if (length < 43 || length > 128) throw new RangeError("A PKCE verifier is 43 to 128 characters long.");
  const out: string[] = [];
  const buf = new Uint8Array(length * 2);
  while (out.length < length) {
    webCrypto().getRandomValues(buf);
    for (const b of buf) {
      if (b < 256 - (256 % VERIFIER_CHARS.length)) out.push(VERIFIER_CHARS[b % VERIFIER_CHARS.length]!);
      if (out.length === length) break;
    }
  }
  return out.join("");
}

export async function challengeFor(verifier: string): Promise<string> {
  const digest = await webCrypto().subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64url(new Uint8Array(digest));
}

export interface PkcePair {
  verifier: string;
  challenge: string;
  method: "S256";
}

export async function createPkcePair(length = 64): Promise<PkcePair> {
  const verifier = randomString(length);
  return { verifier, challenge: await challengeFor(verifier), method: "S256" };
}

/**
 * Pure TypeScript ephemeral X25519 (RFC 7748) + HKDF-SHA256 (RFC 5869) + ChaCha20-Poly1305 (RFC 8439)
 * Works in all modern browsers on BOTH plain intranet HTTP and HTTPS without requiring window.crypto.subtle.
 */

export interface EncryptedSecretEnvelope {
  alg: string;
  server_public_key: string;
  nonce: string;
  ciphertext: string;
}

export interface EphemeralKeyPair {
  privateKey: Uint8Array;
  publicKeyB64: string;
}

const TRANSIT_ALG = 'X25519-HKDF-SHA256-CHACHA20POLY1305';
const TRANSIT_INFO = new TextEncoder().encode('pve-portal-secret-transit-v1');

// ---------- Base64 & Byte Helpers ----------

function bytesToBase64(bytes: Uint8Array): string {
  let bin = '';
  for (let i = 0; i < bytes.length; i++) {
    bin += String.fromCharCode(bytes[i]);
  }
  return btoa(bin);
}

function base64ToBytes(b64: string): Uint8Array {
  const bin = atob(b64.trim());
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    out[i] = bin.charCodeAt(i);
  }
  return out;
}

function concatBytes(...chunks: Uint8Array[]): Uint8Array {
  let total = 0;
  for (const c of chunks) total += c.length;
  const out = new Uint8Array(total);
  let off = 0;
  for (const c of chunks) {
    out.set(c, off);
    off += c.length;
  }
  return out;
}

function constantTimeEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a[i] ^ b[i];
  }
  return diff === 0;
}

// ---------- X25519 (RFC 7748) ----------

const P25519 = (1n << 255n) - 19n;
const A24 = 121665n;

function modP(x: bigint): bigint {
  const r = x % P25519;
  return r >= 0n ? r : r + P25519;
}

function powModP(base: bigint, exp: bigint): bigint {
  let result = 1n;
  let b = modP(base);
  let e = exp;
  while (e > 0n) {
    if ((e & 1n) === 1n) {
      result = (result * b) % P25519;
    }
    b = (b * b) % P25519;
    e >>= 1n;
  }
  return result;
}

function decodeLittleEndian(bytes: Uint8Array): bigint {
  let n = 0n;
  for (let i = bytes.length - 1; i >= 0; i--) {
    n = (n << 8n) | BigInt(bytes[i]);
  }
  return n;
}

function encodeLittleEndian32(n: bigint): Uint8Array {
  const out = new Uint8Array(32);
  let x = modP(n);
  for (let i = 0; i < 32; i++) {
    out[i] = Number(x & 0xffn);
    x >>= 8n;
  }
  return out;
}

export function x25519ScalarMult(scalar: Uint8Array, uBytes: Uint8Array): Uint8Array {
  if (scalar.length !== 32 || uBytes.length !== 32) {
    throw new Error('X25519 key material must be 32 bytes');
  }
  const kBytes = new Uint8Array(scalar);
  kBytes[0] &= 248;
  kBytes[31] &= 127;
  kBytes[31] |= 64;
  const k = decodeLittleEndian(kBytes);

  const uCopy = new Uint8Array(uBytes);
  uCopy[31] &= 127;
  const x1 = modP(decodeLittleEndian(uCopy));

  let x2 = 1n;
  let z2 = 0n;
  let x3 = x1;
  let z3 = 1n;
  let swap = 0n;

  for (let t = 254n; t >= 0n; t--) {
    const kt = (k >> t) & 1n;
    swap ^= kt;
    if (swap === 1n) {
      [x2, x3] = [x3, x2];
      [z2, z3] = [z3, z2];
    }
    swap = kt;

    const A = modP(x2 + z2);
    const AA = modP(A * A);
    const B = modP(x2 - z2);
    const BB = modP(B * B);
    const E = modP(AA - BB);
    const C = modP(x3 + z3);
    const D = modP(x3 - z3);
    const DA = modP(D * A);
    const CB = modP(C * B);
    x3 = modP((DA + CB) * (DA + CB));
    z3 = modP(x1 * modP((DA - CB) * (DA - CB)));
    x2 = modP(AA * BB);
    z2 = modP(E * modP(AA + modP(A24 * E)));
  }

  if (swap === 1n) {
    [x2, x3] = [x3, x2];
    [z2, z3] = [z3, z2];
  }

  const res = modP(x2 * powModP(z2, P25519 - 2n));
  return encodeLittleEndian32(res);
}

const X25519_BASEPOINT = new Uint8Array(32);
X25519_BASEPOINT[0] = 9;

export function generateEphemeralX25519(): EphemeralKeyPair {
  const privateKey = new Uint8Array(32);
  crypto.getRandomValues(privateKey);
  const publicKey = x25519ScalarMult(privateKey, X25519_BASEPOINT);
  return {
    privateKey,
    publicKeyB64: bytesToBase64(publicKey),
  };
}

// ---------- SHA-256, HMAC-SHA256, HKDF-SHA256 (RFC 5869) ----------

const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

function rotr32(x: number, n: number): number {
  return (x >>> n) | (x << (32 - n));
}

export function sha256(data: Uint8Array): Uint8Array {
  let h0 = 0x6a09e667;
  let h1 = 0xbb67ae85;
  let h2 = 0x3c6ef372;
  let h3 = 0xa54ff53a;
  let h4 = 0x510e527f;
  let h5 = 0x9b05688c;
  let h6 = 0x1f83d9ab;
  let h7 = 0x5be0cd19;

  const bitLen = BigInt(data.length) * 8n;
  const paddedLen = Math.ceil((data.length + 9) / 64) * 64;
  const padded = new Uint8Array(paddedLen);
  padded.set(data);
  padded[data.length] = 0x80;
  const view = new DataView(padded.buffer);
  view.setUint32(paddedLen - 8, Number((bitLen >> 32n) & 0xffffffffn), false);
  view.setUint32(paddedLen - 4, Number(bitLen & 0xffffffffn), false);

  const w = new Uint32Array(64);
  for (let off = 0; off < paddedLen; off += 64) {
    for (let i = 0; i < 16; i++) {
      w[i] = view.getUint32(off + i * 4, false);
    }
    for (let i = 16; i < 64; i++) {
      const s0 = rotr32(w[i - 15], 7) ^ rotr32(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr32(w[i - 2], 17) ^ rotr32(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }

    let a = h0;
    let b = h1;
    let c = h2;
    let d = h3;
    let e = h4;
    let f = h5;
    let g = h6;
    let h = h7;

    for (let i = 0; i < 64; i++) {
      const S1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
      const ch = (e & f) ^ (~e & g);
      const temp1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
      const S0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (S0 + maj) >>> 0;

      h = g;
      g = f;
      f = e;
      e = (d + temp1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) >>> 0;
    }

    h0 = (h0 + a) >>> 0;
    h1 = (h1 + b) >>> 0;
    h2 = (h2 + c) >>> 0;
    h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0;
    h5 = (h5 + f) >>> 0;
    h6 = (h6 + g) >>> 0;
    h7 = (h7 + h) >>> 0;
  }

  const out = new Uint8Array(32);
  const outView = new DataView(out.buffer);
  outView.setUint32(0, h0, false);
  outView.setUint32(4, h1, false);
  outView.setUint32(8, h2, false);
  outView.setUint32(12, h3, false);
  outView.setUint32(16, h4, false);
  outView.setUint32(20, h5, false);
  outView.setUint32(24, h6, false);
  outView.setUint32(28, h7, false);
  return out;
}

export function hmacSha256(key: Uint8Array, msg: Uint8Array): Uint8Array {
  const blockSize = 64;
  const k = new Uint8Array(blockSize);
  if (key.length > blockSize) {
    k.set(sha256(key));
  } else {
    k.set(key);
  }
  const ipad = new Uint8Array(blockSize);
  const opad = new Uint8Array(blockSize);
  for (let i = 0; i < blockSize; i++) {
    ipad[i] = k[i] ^ 0x36;
    opad[i] = k[i] ^ 0x5c;
  }
  const inner = sha256(concatBytes(ipad, msg));
  return sha256(concatBytes(opad, inner));
}

export function hkdfSha256(ikm: Uint8Array, salt: Uint8Array, info: Uint8Array, length: number): Uint8Array {
  const actualSalt = salt.length > 0 ? salt : new Uint8Array(32);
  const prk = hmacSha256(actualSalt, ikm);
  const n = Math.ceil(length / 32);
  const okm = new Uint8Array(n * 32);
  let prev: Uint8Array = new Uint8Array(0);
  for (let i = 1; i <= n; i++) {
    prev = hmacSha256(prk, concatBytes(prev, info, new Uint8Array([i])));
    okm.set(prev, (i - 1) * 32);
  }
  return okm.subarray(0, length);
}

// ---------- ChaCha20-Poly1305 AEAD (RFC 8439) ----------

function rotl32(x: number, n: number): number {
  return ((x << n) | (x >>> (32 - n))) >>> 0;
}

function quarterRound(st: Uint32Array, a: number, b: number, c: number, d: number) {
  st[a] = (st[a] + st[b]) >>> 0;
  st[d] = rotl32(st[d] ^ st[a], 16);
  st[c] = (st[c] + st[d]) >>> 0;
  st[b] = rotl32(st[b] ^ st[c], 12);
  st[a] = (st[a] + st[b]) >>> 0;
  st[d] = rotl32(st[d] ^ st[a], 8);
  st[c] = (st[c] + st[d]) >>> 0;
  st[b] = rotl32(st[b] ^ st[c], 7);
}

function chacha20Block(key: Uint8Array, counter: number, nonce: Uint8Array): Uint8Array {
  const kv = new DataView(key.buffer, key.byteOffset, key.byteLength);
  const nv = new DataView(nonce.buffer, nonce.byteOffset, nonce.byteLength);
  const initial = new Uint32Array([
    0x61707865,
    0x3320646e,
    0x79622d32,
    0x6b206574,
    kv.getUint32(0, true),
    kv.getUint32(4, true),
    kv.getUint32(8, true),
    kv.getUint32(12, true),
    kv.getUint32(16, true),
    kv.getUint32(20, true),
    kv.getUint32(24, true),
    kv.getUint32(28, true),
    counter >>> 0,
    nv.getUint32(0, true),
    nv.getUint32(4, true),
    nv.getUint32(8, true),
  ]);
  const state = new Uint32Array(initial);
  for (let i = 0; i < 10; i++) {
    quarterRound(state, 0, 4, 8, 12);
    quarterRound(state, 1, 5, 9, 13);
    quarterRound(state, 2, 6, 10, 14);
    quarterRound(state, 3, 7, 11, 15);
    quarterRound(state, 0, 5, 10, 15);
    quarterRound(state, 1, 6, 11, 12);
    quarterRound(state, 2, 7, 8, 13);
    quarterRound(state, 3, 4, 9, 14);
  }
  const out = new Uint8Array(64);
  const ov = new DataView(out.buffer);
  for (let i = 0; i < 16; i++) {
    ov.setUint32(i * 4, (state[i] + initial[i]) >>> 0, true);
  }
  return out;
}

const POLY1305_P = (1n << 130n) - 5n;
const POLY1305_R_CLAMP = 0x0ffffffc0ffffffc0ffffffc0fffffffn;

function poly1305Mac(otk: Uint8Array, msg: Uint8Array): Uint8Array {
  const r = decodeLittleEndian(otk.subarray(0, 16)) & POLY1305_R_CLAMP;
  const s = decodeLittleEndian(otk.subarray(16, 32));
  let acc = 0n;
  for (let off = 0; off < msg.length; off += 16) {
    const chunk = msg.subarray(off, Math.min(off + 16, msg.length));
    const n = decodeLittleEndian(chunk) + (1n << BigInt(chunk.length * 8));
    acc = ((acc + n) * r) % POLY1305_P;
  }
  let tag = (acc + s) & ((1n << 128n) - 1n);
  const out = new Uint8Array(16);
  for (let i = 0; i < 16; i++) {
    out[i] = Number(tag & 0xffn);
    tag >>= 8n;
  }
  return out;
}

function u64le(val: number): Uint8Array {
  const out = new Uint8Array(8);
  let x = BigInt(val);
  for (let i = 0; i < 8; i++) {
    out[i] = Number(x & 0xffn);
    x >>= 8n;
  }
  return out;
}

function pad16(len: number): Uint8Array {
  const rem = len % 16;
  return rem === 0 ? new Uint8Array(0) : new Uint8Array(16 - rem);
}

export function chacha20Poly1305Decrypt(
  key: Uint8Array,
  nonce: Uint8Array,
  ciphertextWithTag: Uint8Array,
  aad: Uint8Array
): Uint8Array {
  if (key.length !== 32 || nonce.length !== 12) {
    throw new Error('Invalid ChaCha20-Poly1305 key or nonce length');
  }
  if (ciphertextWithTag.length < 16) {
    throw new Error('Invalid ciphertext length');
  }
  const ct = ciphertextWithTag.subarray(0, ciphertextWithTag.length - 16);
  const tag = ciphertextWithTag.subarray(ciphertextWithTag.length - 16);

  const otk = chacha20Block(key, 0, nonce).subarray(0, 32);
  const macData = concatBytes(aad, pad16(aad.length), ct, pad16(ct.length), u64le(aad.length), u64le(ct.length));
  const expectedTag = poly1305Mac(otk, macData);
  if (!constantTimeEqual(expectedTag, tag)) {
    throw new Error('密文认证校验失败，数据可能被篡改');
  }

  const pt = new Uint8Array(ct.length);
  for (let off = 0, counter = 1; off < ct.length; off += 64, counter++) {
    const ks = chacha20Block(key, counter, nonce);
    const chunkLen = Math.min(64, ct.length - off);
    for (let i = 0; i < chunkLen; i++) {
      pt[off + i] = ct[off + i] ^ ks[i];
    }
  }
  return pt;
}

// ---------- High-level Transit Envelope Decryption ----------

export function decryptSecretEnvelope(
  envelope: EncryptedSecretEnvelope,
  clientPrivateKey: Uint8Array,
  clientPublicKeyB64: string,
  aad: string
): string {
  if (envelope.alg !== TRANSIT_ALG) {
    throw new Error(`不支持的加密算法: ${envelope.alg}`);
  }
  const serverPub = base64ToBytes(envelope.server_public_key);
  const clientPub = base64ToBytes(clientPublicKeyB64);
  const nonce = base64ToBytes(envelope.nonce);
  const ctWithTag = base64ToBytes(envelope.ciphertext);

  const sharedSecret = x25519ScalarMult(clientPrivateKey, serverPub);
  if (!sharedSecret.some((b) => b !== 0)) {
    throw new Error('无效的服务端临时公钥');
  }

  const transitKey = hkdfSha256(sharedSecret, concatBytes(serverPub, clientPub), TRANSIT_INFO, 32);
  const plaintextBytes = chacha20Poly1305Decrypt(transitKey, nonce, ctWithTag, new TextEncoder().encode(aad));
  return new TextDecoder().decode(plaintextBytes);
}

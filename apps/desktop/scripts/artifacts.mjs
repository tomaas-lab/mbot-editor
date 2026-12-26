// Verified download and SHA-256 digest helpers used by stage.mjs.
import { createHash } from "node:crypto";
import { writeFile } from "node:fs/promises";

export function digest(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

export function checksum(text) {
  const token = text.trim().split(/\s+/)[0];
  if (!/^[a-fA-F0-9]{64}$/.test(token)) {
    throw new Error(`Invalid SHA-256 checksum file: ${text.slice(0, 80)}`);
  }
  return token.toLowerCase();
}

export async function download(url, destination) {
  const response = await fetch(url, { redirect: "follow" });
  if (!response.ok) {
    throw new Error(`Failed to download ${url}: HTTP ${response.status}`);
  }
  const bytes = new Uint8Array(await response.arrayBuffer());
  await writeFile(destination, bytes);
  return bytes;
}

export async function verify(bytes, expectedSha256, label) {
  const actual = digest(bytes);
  if (actual !== expectedSha256.toLowerCase()) {
    throw new Error(
      `SHA-256 mismatch for ${label}: expected ${expectedSha256}, got ${actual}`,
    );
  }
}

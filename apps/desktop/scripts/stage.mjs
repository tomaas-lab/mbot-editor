#!/usr/bin/env bun
// Stage the mbot-editor Python wheel, locked requirements, and SHA-256 verified uv sidecar(s).
import { execFileSync } from "node:child_process";
import { chmod, copyFile, mkdir, mkdtemp, readFile, readdir, rename, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { checksum, digest, download, verify } from "./artifacts.mjs";

export const UV_VERSION = "0.14.0";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repoDir = path.resolve(desktopDir, "../..");

export function sidecar(target) {
  const allowed = new Set([
    "aarch64-apple-darwin",
    "x86_64-apple-darwin",
    "x86_64-unknown-linux-gnu",
    "aarch64-unknown-linux-gnu",
  ]);
  if (!allowed.has(target)) {
    throw new Error(`Unsupported desktop target: ${target}`);
  }
  const archive = `uv-${target}.tar.gz`;
  return {
    target,
    archive,
    output: `uv-${target}`,
    url: `https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${archive}`,
  };
}

export function targets(env = process.env, platform = process.platform, arch = process.arch) {
  const explicit = env.MBOT_BUILD_TARGET || env.TAURI_ENV_TARGET_TRIPLE;
  if (explicit && explicit !== "universal-apple-darwin") {
    return [sidecar(explicit).target];
  }
  if (platform === "darwin" || explicit === "universal-apple-darwin") {
    return ["aarch64-apple-darwin", "x86_64-apple-darwin"];
  }
  if (platform === "linux" && ["x64", "arm64"].includes(arch)) {
    return [`${arch === "arm64" ? "aarch64" : "x86_64"}-unknown-linux-gnu`];
  }
  throw new Error(
    `Unsupported host platform ${platform}/${arch}. Set MBOT_BUILD_TARGET to a supported target triple.`,
  );
}

async function stageUv(binariesDir, target) {
  const asset = sidecar(target);
  const outPath = path.join(binariesDir, asset.output);
  const receiptPath = `${outPath}.json`;

  try {
    const saved = JSON.parse(await readFile(receiptPath, "utf8"));
    const currentBytes = await readFile(outPath);
    if (
      saved.version === UV_VERSION &&
      saved.target === target &&
      digest(currentBytes) === saved.binarySha256
    ) {
      console.log(`stage: reusing cached ${asset.output} (${UV_VERSION})`);
      return;
    }
  } catch {
    // Missing or stale cache entry will be re-downloaded below.
  }

  const tempDir = await mkdtemp(path.join(tmpdir(), "mbot-editor-uv-"));
  try {
    console.log(`stage: downloading uv ${UV_VERSION} for ${target}`);
    const archivePath = path.join(tempDir, asset.archive);
    const sumsPath = `${archivePath}.sha256`;
    const extractedPath = path.join(tempDir, "uv");

    const archiveBytes = await download(asset.url, archivePath);
    const sumsBytes = await download(`${asset.url}.sha256`, sumsPath);
    const expected = checksum(new TextDecoder().decode(sumsBytes));
    await verify(archiveBytes, expected, asset.archive);

    const extracted = execFileSync("tar", ["-xOzf", archivePath, `uv-${target}/uv`], {
      maxBuffer: 100 * 1024 * 1024,
    });
    await writeFile(extractedPath, extracted);

    const tmpOut = `${outPath}.tmp`;
    await copyFile(extractedPath, tmpOut);
    await chmod(tmpOut, 0o755);
    await rename(tmpOut, outPath);

    const receipt = {
      version: UV_VERSION,
      target,
      archiveSha256: expected,
      binarySha256: digest(extracted),
    };
    await writeFile(receiptPath, JSON.stringify(receipt, null, 2) + "\n");
  } finally {
    await rm(tempDir, { recursive: true, force: true });
  }
}

export async function stage() {
  const tauriDir = path.join(desktopDir, "src-tauri");
  const engineDir = path.join(repoDir, "packages", "engine");
  const resourcesDir = path.join(tauriDir, "resources");
  const binariesDir = path.join(tauriDir, "binaries");

  await mkdir(resourcesDir, { recursive: true });
  await mkdir(binariesDir, { recursive: true });

  for (const name of await readdir(resourcesDir)) {
    if (/^mbot_editor-.*\.whl$/.test(name)) {
      await rm(path.join(resourcesDir, name));
    }
  }

  const runUv = (args) => execFileSync("uv", args, { stdio: "inherit" });
  runUv(["build", "--wheel", "--project", engineDir, "--out-dir", resourcesDir]);
  runUv([
    "export",
    "--project",
    engineDir,
    "--locked",
    "--no-dev",
    "--no-emit-project",
    "--no-header",
    "--no-annotate",
    "--format",
    "requirements-txt",
    "-q",
    "-o",
    path.join(resourcesDir, "requirements.lock"),
  ]);

  const targetList = targets();
  for (const target of targetList) {
    await stageUv(binariesDir, target);
  }
  console.log(`stage: ready (${targetList.join(", ")})`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  await stage();
}

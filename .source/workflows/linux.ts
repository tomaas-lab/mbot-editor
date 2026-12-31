import { createHash } from 'node:crypto'
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { artifact, cache, defineWorkflow, manual, pullRequest, push, setup } from '@tanstack-source/ci'
import type { StepContext } from '@tanstack-source/ci'
import {
  BUN_EGRESS_HOSTS,
  BUN_VERSION,
  UV_EGRESS_HOSTS,
  fetchVerified,
  hashWorkspaceFiles,
  homeDir,
  installUv,
  linuxArch,
  restoreUvCache,
} from '../lib/toolchain.ts'
import type { LinuxArch, VerifiedDownload } from '../lib/toolchain.ts'

const TAURI_APT_PACKAGES = [
  'ca-certificates',
  'libwebkit2gtk-4.1-dev',
  'build-essential',
  'curl',
  'wget',
  'file',
  'libxdo-dev',
  'libssl-dev',
  'libayatana-appindicator3-dev',
  'librsvg2-dev',
  'patchelf',
  'pkg-config',
] as const
const TAURI_PKG_CONFIG_MODULES = ['webkit2gtk-4.1', 'ayatana-appindicator3-0.1', 'librsvg-2.0', 'openssl'] as const
const APT_SOURCE_FILES = ['/etc/apt/sources.list.d/debian.sources', '/etc/apt/sources.list'] as const
const APT_RETRY_OPTS = ['-o', 'Acquire::Retries=3', '-o', 'Acquire::https::Pipeline-Depth=0'] as const

const PEM_CERTIFICATE = /-----BEGIN CERTIFICATE-----[\s\S]*?-----END CERTIFICATE-----/g
const SYSTEM_CA_BUNDLE = '/etc/ssl/certs/ca-certificates.crt'
const LOCAL_CA_DIR = '/usr/local/share/ca-certificates'

const RUSTUP_VERSION = '1.29.4'
const RUSTUP_INIT: Readonly<Record<LinuxArch, VerifiedDownload>> = {
  x64: {
    url: `https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/x86_64-unknown-linux-gnu/rustup-init`,
    sha256: 'dd881cd289f588cae10e098b675fe77e2dc66cba7246a2ef2381f33a0f363c13',
  },
  arm64: {
    url: `https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/aarch64-unknown-linux-gnu/rustup-init`,
    sha256: '62688ed6e38d7331725d3d7d6029811188350be85d74f07f6edf22929a8a9125',
  },
}

const LINUX_EGRESS = [...new Set([
  'deb.debian.org',
  ...UV_EGRESS_HOSTS,
  ...BUN_EGRESS_HOSTS,
  'static.rust-lang.org',
  'index.crates.io',
  'static.crates.io',
])]

async function installTauriPrerequisites(ctx: StepContext): Promise<void> {
  // Debian's libxdo-dev ships no pkg-config file, so a link probe stands in for it.
  const present = await ctx.sh.nothrow`pkg-config --exists ${[...TAURI_PKG_CONFIG_MODULES]} && command -v patchelf && command -v file && printf 'int main(void){return 0;}' | cc -x c - -o /dev/null -lxdo`
  if (present.code === 0) return

  const aptGet = await ctx.sh.nothrow`command -v apt-get`
  if (process.platform !== 'linux' || process.getuid?.() !== 0 || aptGet.code !== 0) {
    throw new Error(`Missing Tauri Linux prerequisites. Install ${TAURI_APT_PACKAGES.join(' ')}, or run this job with src ci run --docker.`)
  }

  // Source jobs reach the network on port 443 only.
  for (const file of APT_SOURCE_FILES) {
    if (!existsSync(file)) continue
    const text = readFileSync(file, 'utf8')
    const https = text.replaceAll('http://', 'https://')
    if (https !== text) writeFileSync(file, https)
  }
  await ctx.sh`DEBIAN_FRONTEND=noninteractive apt-get ${[...APT_RETRY_OPTS]} update -qq`
  await ctx.sh`DEBIAN_FRONTEND=noninteractive apt-get ${[...APT_RETRY_OPTS]} install -y -qq --no-install-recommends ${[...TAURI_APT_PACKAGES]}`
}

function pemCertificates(file: string): string[] {
  if (!existsSync(file)) return []
  return (readFileSync(file, 'utf8').match(PEM_CERTIFICATE) ?? []).map((pem) => pem.replaceAll('\r\n', '\n').trim())
}

const certificateKey = (pem: string) => pem.replace(/\s+/g, '')

// appimagetool's bundled libcurl reads the system CA store and ignores SSL_CERT_FILE.
async function installJobCaCertificates(ctx: StepContext): Promise<void> {
  if (process.platform !== 'linux' || process.getuid?.() !== 0) return
  const certFile = ctx.env.SSL_CERT_FILE
  if (!certFile || !existsSync(certFile)) return
  if ((await ctx.sh.nothrow`command -v update-ca-certificates`).code !== 0) return

  const trusted = new Set(pemCertificates(SYSTEM_CA_BUNDLE).map(certificateKey))
  const missing = pemCertificates(certFile).filter((pem) => !trusted.has(certificateKey(pem)))
  if (missing.length === 0) return

  mkdirSync(LOCAL_CA_DIR, { recursive: true })
  for (const pem of missing) {
    const digest = createHash('sha256').update(certificateKey(pem)).digest('hex')
    writeFileSync(join(LOCAL_CA_DIR, `source-ci-${digest.slice(0, 16)}.crt`), `${pem}\n`)
  }
  await ctx.sh`update-ca-certificates`
}

async function installRust(ctx: StepContext): Promise<void> {
  const onPath = await ctx.sh.nothrow`command -v cargo && command -v rustc`
  if (onPath.code === 0) return

  const arch = linuxArch('rustup-init')
  const cargoBin = join(homeDir(ctx), '.cargo', 'bin')
  const ready = await ctx.sh.nothrow`${join(cargoBin, 'cargo')} --version && ${join(cargoBin, 'rustc')} --version`
  if (ready.code !== 0) {
    const staging = mkdtempSync(join(tmpdir(), 'rustup-'))
    try {
      const rustupInit = join(staging, 'rustup-init')
      await fetchVerified(ctx, RUSTUP_INIT[arch], rustupInit)
      chmodSync(rustupInit, 0o755)
      await ctx.sh`${rustupInit} -y --profile minimal --default-toolchain stable --no-modify-path`
    } finally {
      rmSync(staging, { recursive: true, force: true })
    }
  }
  ctx.addPath(cargoBin)
}

async function restoreCargoCache(ctx: StepContext): Promise<void> {
  const prefix = `cargo-registry-${process.platform}-${process.arch}-`
  const digest = hashWorkspaceFiles(ctx.workspace, ['apps/desktop/src-tauri/Cargo.lock'])
  await cache({
    key: `${prefix}${digest.slice(0, 16)}`,
    restoreKeys: [prefix],
    paths: ['~/.cargo/registry/cache', '~/.cargo/registry/index', '~/.cargo/git/db'],
  }).do(ctx)
}

export default defineWorkflow('linux', {
  on: [
    push({ branches: ['main', 'ci/**'] }),
    pullRequest({
      paths: [
        'apps/desktop/**',
        'packages/engine/**',
        'cyberpi/**',
        'package.json',
        'bun.lock',
        'turbo.json',
        '.source/workflows/linux.ts',
        '.source/lib/**',
      ],
    }),
    manual(),
  ],
}).job('linux', {
  timeoutMinutes: 45,
  egress: LINUX_EGRESS,
  steps: [
    { name: 'Install Tauri Linux prerequisites', do: installTauriPrerequisites },
    { name: 'Trust job CA certificates', do: installJobCaCertificates },
    setup.bun({ version: BUN_VERSION }),
    { name: 'Install pinned uv', do: (ctx) => installUv(ctx) },
    { name: 'Restore uv cache', do: restoreUvCache },
    { name: 'Install Rust stable toolchain', do: installRust },
    { name: 'Restore Cargo cache', do: restoreCargoCache },
    { name: 'Tool versions', run: 'bun --version\nuv --version\nrustc --version\ncargo --version' },
    { name: 'Install workspace dependencies', run: 'bun install --frozen-lockfile' },
    { name: 'Stage engine wheel and verified uv sidecar', run: 'bun run --filter @mbot-editor/desktop stage' },
    { name: 'Test Rust desktop core', run: 'cargo test --locked', workingDirectory: 'apps/desktop/src-tauri' },
    {
      name: 'Build AppImage and .deb bundles',
      if: (ctx) => ctx.event !== 'pull_request',
      run: 'bun run --filter @mbot-editor/desktop tauri build --bundles deb,appimage',
    },
    {
      ...artifact({
        name: 'mbot-editor-linux-x64-debian13',
        paths: [
          'apps/desktop/src-tauri/target/release/bundle/appimage/*.AppImage',
          'apps/desktop/src-tauri/target/release/bundle/deb/*.deb',
        ],
      }),
      if: (ctx) => ctx.event !== 'pull_request',
    },
  ],
})

import { createHash } from 'node:crypto'
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { basename, dirname, join } from 'node:path'
import { cache } from '@tanstack-source/ci'
import type { StepContext } from '@tanstack-source/ci'

export const BUN_VERSION = '1.5.0'
export const UV_VERSION = '0.14.0'

export type LinuxArch = 'x64' | 'arm64'

export interface VerifiedDownload {
  readonly url: string
  readonly sha256: string
  readonly dir?: string
}

export const UV_PINNED: Readonly<Record<LinuxArch, VerifiedDownload>> = {
  x64: {
    url: `https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz`,
    sha256: '5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9',
    dir: 'uv-x86_64-unknown-linux-gnu',
  },
  arm64: {
    url: `https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-aarch64-unknown-linux-gnu.tar.gz`,
    sha256: '8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef',
    dir: 'uv-aarch64-unknown-linux-gnu',
  },
}

const GITHUB_RELEASE_HOSTS = ['github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'] as const

export const UV_EGRESS_HOSTS = [...GITHUB_RELEASE_HOSTS, 'releases.astral.sh', 'pypi.org', 'files.pythonhosted.org'] as const
export const BUN_EGRESS_HOSTS = [...GITHUB_RELEASE_HOSTS, 'registry.npmjs.org'] as const

export function linuxArch(toolName: string): LinuxArch {
  const { platform, arch } = process
  if (platform === 'linux' && (arch === 'x64' || arch === 'arm64')) return arch
  throw new Error(`${toolName} is pinned for Linux x64 and arm64 only, not ${platform} ${arch}. Run the job with src ci run --docker.`)
}

export function homeDir(ctx: StepContext): string {
  return ctx.env.HOME || homedir()
}

export function sha256File(filePath: string): string {
  return createHash('sha256').update(readFileSync(filePath)).digest('hex')
}

export function hashWorkspaceFiles(workspace: string, relPaths: readonly string[]): string {
  const hash = createHash('sha256')
  for (const relPath of relPaths) hash.update(`${relPath}\0${sha256File(join(workspace, relPath))}\n`)
  return hash.digest('hex')
}

export async function fetchVerified(ctx: StepContext, download: VerifiedDownload, dest: string): Promise<void> {
  const partial = `${dest}.partial`
  await ctx.sh`curl -fsSL --retry 3 -o ${partial} ${download.url}`
  const digest = sha256File(partial)
  if (digest !== download.sha256) {
    rmSync(partial, { force: true })
    throw new Error(`SHA-256 mismatch for ${download.url}: expected ${download.sha256}, got ${digest}`)
  }
  renameSync(partial, dest)
}

export async function installUv(ctx: StepContext, options: { ensurePython313?: boolean } = {}): Promise<void> {
  const ensurePython313 = options.ensurePython313 ?? false
  const arch = linuxArch('uv')
  const download = UV_PINNED[arch]
  await cache({
    key: `uv-pinned-${arch}-${UV_VERSION}-${download.sha256.slice(0, 16)}${ensurePython313 ? '-py313' : ''}`,
    paths: ['~/.uv-pinned'],
  }).do(ctx)

  const root = join(homeDir(ctx), '.uv-pinned')
  const binDir = join(root, 'bin')
  const uv = join(binDir, 'uv')
  const marker = join(root, 'sha256')
  const installed = existsSync(uv) && existsSync(join(binDir, 'uvx')) &&
    existsSync(marker) && readFileSync(marker, 'utf8') === download.sha256
  if (!installed) {
    mkdirSync(binDir, { recursive: true })
    const staging = mkdtempSync(join(root, 'download-'))
    try {
      const archive = join(staging, 'uv.tar.gz')
      await fetchVerified(ctx, download, archive)
      await ctx.sh`tar -xzf ${archive} -C ${staging}`
      for (const name of ['uv', 'uvx']) {
        const dest = join(binDir, name)
        renameSync(join(staging, download.dir ?? '', name), dest)
        chmodSync(dest, 0o755)
      }
      writeFileSync(marker, download.sha256)
    } finally {
      rmSync(staging, { recursive: true, force: true })
    }
  }
  ctx.addPath(binDir)

  if (ensurePython313) await ensurePython313OnPath(ctx, uv, join(root, 'python'))
}

async function ensurePython313OnPath(ctx: StepContext, uv: string, installDir: string): Promise<void> {
  const current = await ctx.sh.nothrow`python3 -c ${'import sys; raise SystemExit(0 if sys.version_info >= (3, 13) else 1)'}`
  if (current.code === 0) return

  const find = () => ctx.sh.nothrow`UV_PYTHON_INSTALL_DIR=${installDir} ${uv} python find --managed-python --no-project 3.13`
  let found = await find()
  if (found.code !== 0) {
    await ctx.sh`UV_PYTHON_INSTALL_DIR=${installDir} ${uv} python install --no-bin 3.13`
    found = await find()
  }
  if (found.code !== 0) throw new Error('uv installed Python 3.13 but cannot find it')

  const interpreter = found.stdout.trim()
  const pythonBin = dirname(interpreter)
  const python3 = join(pythonBin, 'python3')
  if (!existsSync(python3)) symlinkSync(basename(interpreter), python3)
  ctx.addPath(pythonBin)
}

export async function restoreUvCache(ctx: StepContext): Promise<void> {
  const prefix = `uv-cache-${process.platform}-${process.arch}-${UV_VERSION}-`
  const digest = hashWorkspaceFiles(ctx.workspace, ['packages/engine/uv.lock', 'packages/engine/pyproject.toml'])
  await cache({ key: `${prefix}${digest.slice(0, 16)}`, paths: ['~/.cache/uv'], restoreKeys: [prefix] }).do(ctx)
}

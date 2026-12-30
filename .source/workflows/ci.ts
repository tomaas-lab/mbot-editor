import { defineWorkflow, manual, pullRequest, push, setup } from '@tanstack-source/ci'
import { BUN_EGRESS_HOSTS, BUN_VERSION, UV_EGRESS_HOSTS, installUv, restoreUvCache } from '../lib/toolchain.ts'

export default defineWorkflow('ci', {
  on: [push({ branches: ['main', 'ci/**'] }), pullRequest(), manual()],
}).job('engine', {
  user: 'nonroot',
  timeoutMinutes: 20,
  egress: [...new Set([...UV_EGRESS_HOSTS, ...BUN_EGRESS_HOSTS])],
  steps: [
    setup.bun({ version: BUN_VERSION }),
    { name: 'Install pinned uv and Python 3.13', do: (ctx) => installUv(ctx, { ensurePython313: true }) },
    { name: 'Restore uv cache', do: restoreUvCache },
    { name: 'Tool versions', run: 'python3 --version\nuv --version\nbun --version' },
    { name: 'Install workspace dependencies', run: 'bun install --frozen-lockfile' },
    { name: 'Run Python unit tests', run: 'python3 -m unittest discover -s tests -v' },
    {
      name: 'Check and pack CyberPi apps',
      run: 'python3 tools/mblock.py check --repo-only\npython3 tools/mblock.py pack --all --repo-only',
    },
    { name: 'Build engine wheel', run: 'uv build --wheel --project packages/engine --out-dir packages/engine/dist' },
    { name: 'Run desktop staging tests', run: 'bun run --filter @mbot-editor/desktop test' },
  ],
})

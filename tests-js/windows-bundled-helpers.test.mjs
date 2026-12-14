import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { expect, test } from 'vitest'

test('Windows packaged-update helper contracts run in the ordinary JS lane', () => {
  const suite = fileURLToPath(new URL('../tests/install/e2e-assets/windows-bundled-helpers.test.mjs', import.meta.url))
  const output = execFileSync(process.execPath, ['--test', suite], { encoding: 'utf8', timeout: 30_000 })
  expect(output).toMatch(/(?:fail 0|# fail 0)/)
  // fork: vitest's 5 s default undercut the child's own 30 s budget on a 4-vCPU runner running
  // every JS check at once (red twice on the v1.0.3 merge, PR 645); upstream sizes for 16 cores.
}, 30_000)

// Dumps the OpenAPI document from the backend app (no server needed) and
// generates src/api/schema.d.ts. `--check` regenerates into a temp dir and
// fails if the committed files differ.
import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const check = process.argv.includes('--check')
const specPath = join(root, 'openapi.json')
const schemaPath = join(root, 'src/api/schema.d.ts')

const dump = `
import json
from ahoy.app import create_app
from ahoy.config import Settings
app = create_app(Settings(_env_file=None, ahoy_env="test"), "mock", "mock")
print(json.dumps(app.openapi(), indent=2, sort_keys=True))
`

function generate(specOut, schemaOut) {
  const json = execFileSync('uv', ['run', '--frozen', 'python', '-c', dump], {
    cwd: join(root, '../backend'),
    env: { ...process.env, AHOY_ENV: 'test' },
    encoding: 'utf8',
    maxBuffer: 64 * 1024 * 1024,
  })
  JSON.parse(json) // fail early on non-JSON output
  writeFileSync(specOut, json.trimEnd() + '\n')
  execFileSync(join(root, 'node_modules/.bin/openapi-typescript'), [specOut, '-o', schemaOut], {
    cwd: root,
    stdio: 'inherit',
  })
}

if (!check) {
  generate(specPath, schemaPath)
  console.log('wrote openapi.json and src/api/schema.d.ts')
} else {
  const tmp = mkdtempSync(join(tmpdir(), 'ahoy-types-'))
  try {
    generate(join(tmp, 'openapi.json'), join(tmp, 'schema.d.ts'))
    const stale = []
    for (const [fresh, committed] of [
      [join(tmp, 'openapi.json'), specPath],
      [join(tmp, 'schema.d.ts'), schemaPath],
    ]) {
      if (
        !existsSync(committed) ||
        readFileSync(fresh, 'utf8') !== readFileSync(committed, 'utf8')
      ) {
        stale.push(committed)
      }
    }
    if (stale.length > 0) {
      console.error(`Generated types are stale: ${stale.join(', ')}\nRun: npm run gen:types`)
      process.exit(1)
    }
    console.log('generated types are up to date')
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
}

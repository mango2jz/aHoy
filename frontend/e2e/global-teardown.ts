import { stopBackend } from './backend.ts'
import { stopRunner } from './runner.ts'

export default async function globalTeardown(): Promise<void> {
  await stopBackend()
  await stopRunner()
}

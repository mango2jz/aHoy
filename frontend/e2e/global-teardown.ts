import { stopBackend } from './backend.ts'

export default async function globalTeardown(): Promise<void> {
  await stopBackend()
}

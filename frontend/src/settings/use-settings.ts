import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type ResponseBody } from '../api/client'

export type SettingsView = ResponseBody<'/api/me/settings', 'get'>
export type CommandMode = SettingsView['mode']
export type SettingsPatch = Partial<Pick<SettingsView, 'mode' | 'allowlist' | 'model'>>

export const MODE_ORDER: readonly CommandMode[] = ['read_only', 'safe', 'auto']

export interface UseSettings {
  settings: SettingsView | null
  /** Set when the last save failed (the change was rolled back); cleared by the next save. */
  error: boolean
  /** Time of the last successful save, or null. */
  savedAt: Date | null
  save: (patch: SettingsPatch) => void
}

/**
 * The signed-in user's settings. `save` is optimistic: the change shows at once and is
 * rolled back to the last server-confirmed value if the PUT fails. Only the newest save
 * decides the final state, so a slow older response never overwrites a newer choice.
 */
export function useSettings(enabled = true): UseSettings {
  const [settings, setSettings] = useState<SettingsView | null>(null)
  const [error, setError] = useState(false)
  const [savedAt, setSavedAt] = useState<Date | null>(null)
  const current = useRef<SettingsView | null>(null)
  const confirmed = useRef<SettingsView | null>(null)
  const seq = useRef(0)

  useEffect(() => {
    if (!enabled) return
    let alive = true
    api
      .get('/api/me/settings')
      .then((s) => {
        if (!alive || current.current) return
        current.current = s
        confirmed.current = s
        setSettings(s)
      })
      .catch(() => undefined) // 401 redirects inside the client
    return () => {
      alive = false
    }
  }, [enabled])

  const save = useCallback((patch: SettingsPatch) => {
    const base = current.current
    if (!base) return
    const next = { ...base, ...patch }
    current.current = next
    setSettings(next)
    setError(false)
    const mine = ++seq.current
    api
      .put('/api/me/settings', {
        body: { mode: next.mode, allowlist: next.allowlist, model: next.model },
      })
      .then((s) => {
        if (mine !== seq.current) return
        confirmed.current = s
        current.current = s
        setSettings(s)
        setSavedAt(new Date())
      })
      .catch(() => {
        if (mine !== seq.current) return
        current.current = confirmed.current
        setSettings(confirmed.current)
        setError(true)
      })
  }, [])

  return { settings, error, savedAt, save }
}

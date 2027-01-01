import { useCallback, useEffect, useRef, useState } from 'react'
import {
  askScene,
  deleteMade,
  fetchAiStatus,
  fetchBackgrounds,
  fetchOverlays,
  setBrightness,
  setScene,
  turnOff,
} from './api'
import type { Item, Job, Overlay, OverlaySel, Params } from './api'
import { useThrottledCallback } from './useThrottle'

const POLL_MS = 5000
const MAKING_POLL_MS = 2000 // while a background is being made
// After a local tweak, ignore the server's copy of the params for this long: the
// throttled commit may not have landed yet, and adopting the older value would
// snap a slider back mid-drag.
const EDIT_QUIET_MS = 2000

/** Split a composed scene name ("plasma-clock-date") back into the selection.
 * Names contain no dashes, so a plain split + membership check is unambiguous. */
function parseSelection(
  current: string | null,
  bgNames: Set<string>,
  ovNames: Set<string>,
): { background: string | null; overlays: string[] } {
  if (!current) return { background: null, overlays: [] }
  const parts = current.split('-')
  return {
    background: parts.find((p) => bgNames.has(p)) ?? null,
    overlays: parts.filter((p) => ovNames.has(p)),
  }
}

function hexToRgb(hex: string): [number, number, number] {
  const h = hex.replace('#', '')
  return [
    parseInt(h.slice(0, 2), 16) || 0,
    parseInt(h.slice(2, 4), 16) || 0,
    parseInt(h.slice(4, 6), 16) || 0,
  ]
}

function rgbToHex(rgb: [number, number, number]): string {
  return '#' + rgb.map((v) => v.toString(16).padStart(2, '0')).join('')
}

/**
 * Owns all panel state. A scene = one background (a preset or a picked color)
 * + any number of overlays, each with its own tunable params (color/font/
 * position), at a global brightness. Any change recomposes and applies
 * optimistically, then reconciles against the daemon on the next poll.
 *
 * The daemon only reports the composed scene NAME (not params), so param state
 * lives here and rides along in every composition.
 */
export function usePanel() {
  const [backgrounds, setBackgrounds] = useState<Item[]>([])
  const [overlays, setOverlays] = useState<Overlay[]>([])
  const [background, setBackground] = useState<string | null>(null)
  const [active, setActive] = useState<string[]>([]) // active overlay names
  const [params, setParams] = useState<Record<string, Params>>({}) // per-overlay overrides
  const [color, setColorState] = useState('#8b5cf6') // last-picked solid color
  const [brightness, setBrightnessState] = useState(40)
  const [loading, setLoading] = useState(true)
  // Two kinds, kept apart so that the next good poll doesn't wipe the reason a
  // request failed before anyone has read it.
  const [error, setError] = useState<string | null>(null)
  const [pollError, setPollError] = useState<string | null>(null)
  // Whether the server has a key. null until it answers — the ask box is always
  // rendered, so this only decides whether it's usable or explains itself.
  const [ai, setAi] = useState<boolean | null>(null)
  const [asking, setAsking] = useState(false)
  const [note, setNote] = useState<string | null>(null) // the model's one-liner

  const [job, setJob] = useState<Job | null>(null)
  // A finished job's outcome is news once: any later action retires it. Starts
  // unset so that loading the page doesn't announce an old one.
  const [seenJob, setSeenJob] = useState<number | null>(null)

  const pending = useRef(false)
  const lastEdit = useRef(0)

  const refresh = useCallback(async () => {
    if (pending.current) return
    try {
      // Overlays too: the ask box can add one, from this phone or another.
      const [state, { overlays: ovs }] = await Promise.all([fetchBackgrounds(), fetchOverlays()])
      if (pending.current) return
      const { backgrounds: bgs, current, selection } = state
      const latest = state.job ?? null
      setBackgrounds(bgs)
      setOverlays(ovs)
      setJob(latest)
      setSeenJob((seen) => seen ?? (latest && latest.state !== 'making' ? latest.id : 0))
      // "color" is a valid background even though it's not in the preset list.
      const names = new Set([...bgs.map((b) => b.name), 'color'])
      // The server's own record is exact. The scene name is the fallback for
      // after a server restart; it is capped in length, so it can lose a name.
      const sel = selection
        ? { background: selection.background, overlays: selection.overlays.map((o) => o.name) }
        : parseSelection(current, names, new Set(ovs.map((o) => o.name)))
      setBackground(sel.background)
      setActive(sel.overlays)
      // The server remembers the params it last applied. Take them, so a reload
      // or a second phone starts from what's on the panel — otherwise the next
      // background tap would send this client's empty params and reset every
      // overlay to its defaults.
      if (selection && Date.now() - lastEdit.current > EDIT_QUIET_MS) {
        setParams((prev) => {
          const next = { ...prev }
          for (const o of selection.overlays) next[o.name] = { ...(o.params ?? {}) }
          return next
        })
        if (selection.color) setColorState(rgbToHex(selection.color))
      }
      setPollError(null)
    } catch (err) {
      setPollError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [])

  const making = job?.state === 'making'

  useEffect(() => {
    fetchAiStatus()
      .then((s) => setAi(s.enabled))
      .catch(() => setAi(false)) // older server without the endpoint -> box explains itself
  }, [])

  useEffect(() => {
    void refresh()
    const id = setInterval(() => void refresh(), making ? MAKING_POLL_MS : POLL_MS)
    return () => clearInterval(id)
  }, [refresh, making])

  const retireJob = useCallback(() => {
    if (job && job.state !== 'making') setSeenJob(job.id)
  }, [job])

  const apply = useCallback(
    async (bg: string | null, ovs: string[], action: () => Promise<unknown>) => {
      const prev = { bg: background, ovs: active }
      pending.current = true
      setBackground(bg)
      setActive(ovs)
      setError(null)
      setNote(null) // any manual change makes the model's line stale
      retireJob()
      try {
        await action()
      } catch (err) {
        setBackground(prev.bg)
        setActive(prev.ovs)
        setError(err instanceof Error ? err.message : String(err))
      } finally {
        pending.current = false
      }
      void refresh()
    },
    [background, active, refresh, retireJob],
  )

  // overlay names -> selections, attaching each overlay's current param overrides.
  const select = useCallback(
    (names: string[], overrides: Record<string, Params> = params): OverlaySel[] =>
      names.map((n) => ({ name: n, params: overrides[n] ?? {} })),
    [params],
  )

  // opts for the currently-selected background (carries the color when it's "color")
  const bgOpts = useCallback(
    (bg: string) =>
      bg === 'color' ? { color: hexToRgb(color), brightness } : { brightness },
    [color, brightness],
  )

  // Continuous controls (brightness / position sliders, color pickers) fire a
  // flood of onChange events per drag. We update local state instantly for a
  // responsive UI but THROTTLE the actual panel command — ~one per 150ms while
  // dragging, plus a guaranteed final one on release. This is what stops the
  // daemon from being buried in commands.
  const commitScene = useThrottledCallback(
    (bg: string, names: string[], ps: Record<string, Params>, br: number, hex: string) => {
      const opts = bg === 'color' ? { color: hexToRgb(hex), brightness: br } : { brightness: br }
      const sel: OverlaySel[] = names.map((n) => ({ name: n, params: ps[n] ?? {} }))
      void setScene(bg, sel, opts).then(
        () => setError(null),
        (err) => setError(err instanceof Error ? err.message : String(err)),
      )
    },
    150,
  )

  const commitBrightness = useThrottledCallback((v: number) => {
    void setBrightness(v).then(
      () => setError(null),
      (err) => setError(err instanceof Error ? err.message : String(err)),
    )
  }, 150)

  const pickBackground = useCallback(
    (name: string) => apply(name, active, () => setScene(name, select(active), { brightness })),
    [apply, active, select, brightness],
  )

  const toggleOverlay = useCallback(
    (name: string) => {
      const bg = background ?? backgrounds.find((b) => b.name === 'black')?.name ?? backgrounds[0]?.name
      if (!bg) return
      const next = active.includes(name) ? active.filter((x) => x !== name) : [...active, name]
      void apply(bg, next, () => setScene(bg, select(next), bgOpts(bg)))
    },
    [apply, background, active, backgrounds, select, bgOpts],
  )

  const pickColor = useCallback(
    (hex: string) => {
      lastEdit.current = Date.now()
      setColorState(hex)
      setBackground('color') // optimistic; the throttled commit pushes it to the panel
      commitScene('color', active, params, brightness, hex)
    },
    [active, params, brightness, commitScene],
  )

  // Tune one parameter of an active overlay (e.g. clock color / position).
  const setOverlayParam = useCallback(
    (name: string, key: string, value: Params[string]) => {
      if (!background) return
      const next = { ...params, [name]: { ...(params[name] ?? {}), [key]: value } }
      lastEdit.current = Date.now()
      setParams(next)
      commitScene(background, active, next, brightness, color)
    },
    [background, active, params, brightness, color, commitScene],
  )

  const changeBrightness = useCallback(
    (value: number) => {
      setBrightnessState(value)
      commitBrightness(value) // live + throttled; persists via future compositions
    },
    [commitBrightness],
  )

  const off = useCallback(() => apply(null, [], turnOff), [apply])

  /** Describe a scene in words. The server does the choosing and the applying,
   * then reports back what it picked — we adopt that wholesale so the buttons,
   * sliders and editors all show what is actually on the panel. */
  const ask = useCallback(
    async (prompt: string) => {
      pending.current = true // hold off the poll until we've taken the answer
      setAsking(true)
      setError(null)
      setNote(null)
      retireJob()
      try {
        const res = await askScene(prompt)
        if (res.job) {
          setJob(res.job) // the panel hasn't changed; the poll takes it from here
          return
        }
        setBackground(res.background)
        setActive(res.overlays.map((o) => o.name))
        setParams((prev) => {
          const next = { ...prev }
          for (const o of res.overlays) {
            if (o.params) next[o.name] = { ...(next[o.name] ?? {}), ...o.params }
          }
          return next
        })
        if (typeof res.brightness === 'number') setBrightnessState(res.brightness)
        if (res.color) setColorState(rgbToHex(res.color))
        setNote(res.note || null)
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err))
      } finally {
        setAsking(false)
        pending.current = false
        void refresh()
      }
    },
    [refresh, retireJob],
  )

  const remove = useCallback(
    async (name: string) => {
      setError(null)
      try {
        await deleteMade(name)
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err))
      }
      void refresh()
    },
    [refresh],
  )

  return {
    backgrounds,
    overlays,
    background,
    active,
    params,
    color,
    brightness,
    loading,
    error: error ?? pollError,
    askFailed: error !== null || job?.state === 'failed',
    ai,
    asking,
    note,
    job: job && (making || job.id !== seenJob) ? job : null,
    pickBackground,
    toggleOverlay,
    setOverlayParam,
    pickColor,
    changeBrightness,
    off,
    ask,
    remove,
  }
}

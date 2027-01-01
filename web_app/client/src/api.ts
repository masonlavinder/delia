/** Typed wrapper over the Flask control API in `web_app/server`. */

export type Item = {
  name: string
  /** Presentation hint from the server; may be absent. */
  emoji: string | null
  /** Created by the ask box, so it can be deleted. Built-ins can't. */
  made?: boolean
  /** Shows live data from the network; the UI marks those in the second hue. */
  dynamic?: boolean
}

/** A background being made on the server, or the last one that was. */
export type Job = {
  id: number
  name: string
  emoji: string | null
  state: 'making' | 'done' | 'failed'
  /** Whether it went on the panel; false if the scene was changed meanwhile. */
  shown: boolean
  error: string | null
}

/** One tunable parameter of an overlay, as described by the server. */
export type ParamSpec =
  | { type: 'text'; max_length: number; default: string }
  | { type: 'color'; default: [number, number, number] }
  | { type: 'font'; options: string[]; default: string }
  | { type: 'int'; min: number; max: number; default: number; unit?: string }

export type ParamValue = [number, number, number] | string | number
export type Params = Record<string, ParamValue>

/** An overlay plus the spec of what's editable about it (color/font/position).
 * `dynamic` means it fetches live data off the network — the UI marks those in
 * the second hue. Optional: a client can be deployed ahead of its server. */
export type Overlay = Item & {
  params: Record<string, ParamSpec>
}

/** An overlay selection sent to the panel: its name + any param overrides. */
export type OverlaySel = { name: string; params?: Params }

/** What the scene playing now was composed from, overlay params included —
 * the server's memory of the last apply, so every client starts from it. */
export type Selection = {
  background: string
  overlays: OverlaySel[]
  color?: [number, number, number] | null
}

export type BackgroundsState = {
  backgrounds: Item[]
  /** Composed name of the scene rendering now (e.g. "plasma-clock"), or null when off. */
  current: string | null
  /** Absent from an older server, null when the server doesn't know. */
  selection?: Selection | null
  /** Null when nothing has been made since the server started. */
  job?: Job | null
}

/** The server's `{ok, error?}` envelope. Errors are surfaced, never swallowed. */
type Result = { ok: boolean; error?: string }

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  const body = (await res.json().catch(() => null)) as (T & Partial<Result>) | null
  if (!res.ok || body === null) {
    throw new Error(body?.error ?? `${path} failed (${res.status})`)
  }
  return body
}

export function fetchBackgrounds(): Promise<BackgroundsState> {
  return request<BackgroundsState>('/api/backgrounds')
}

export function fetchOverlays(): Promise<{ overlays: Overlay[] }> {
  return request<{ overlays: Overlay[] }>('/api/overlays')
}

/** Set the panel to a background with zero or more overlays composited on top.
 * Each overlay may carry `params` overrides (color/font/position). `color` is
 * used when background is "color"; `brightness` (1-100) rides along so it
 * persists across scene switches. */
export function setScene(
  background: string,
  overlays: OverlaySel[],
  opts: { color?: [number, number, number]; brightness?: number } = {},
): Promise<Result> {
  return request<Result>('/api/scene', {
    method: 'POST',
    body: JSON.stringify({ background, overlays, ...opts }),
  })
}

/** Set panel brightness live (1-100). */
export function setBrightness(value: number): Promise<Result> {
  return request<Result>('/api/brightness', {
    method: 'POST',
    body: JSON.stringify({ value }),
  })
}

export function turnOff(): Promise<Result> {
  return request<Result>('/api/off', { method: 'POST' })
}

/** Whether the server has an API key, i.e. whether to show the ask box. */
export type AiStatus = { enabled: boolean; model: string | null }

/** What the model chose, echoed back so the UI reflects the panel immediately. */
export type AiScene = {
  job?: undefined
  background: string
  overlays: OverlaySel[]
  brightness?: number
  color?: [number, number, number]
  /** One short line describing the choice, for the status row. */
  note: string
}

/** Nothing on the shelf fitted, so a new background is being made. The panel is
 * left alone until it's ready; progress arrives with the normal poll. */
export type AiMaking = { job: Job; note: string }

/** Delete something the ask box made. */
export function deleteMade(name: string): Promise<Result> {
  return request<Result>(`/api/library/${encodeURIComponent(name)}`, { method: 'DELETE' })
}

export function fetchAiStatus(): Promise<AiStatus> {
  return request<AiStatus>('/api/ai')
}

/** Describe a scene in words; the server has a model pick from the registry and
 * applies the result like a button tap, or starts making something new. */
export function askScene(prompt: string): Promise<AiScene | AiMaking> {
  return request<AiScene | AiMaking>('/api/ai/scene', {
    method: 'POST',
    body: JSON.stringify({ prompt }),
  })
}

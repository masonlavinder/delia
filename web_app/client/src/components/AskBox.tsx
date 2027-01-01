import { useEffect, useRef, useState } from 'react'

type Props = {
  /** Whether the server has AI credentials. `null` while we're still asking it — treated
   * as enabled so the box doesn't flash a disabled state on every load. */
  enabled: boolean | null
  /** Thinking about a request, or making what it asked for. */
  working: boolean
  /** The last request didn't work out, so its words are worth keeping. */
  failed: boolean
  onAsk: (prompt: string) => void
}

/** Describe a scene in words. The server has a model pick from the same
 * backgrounds and overlays the tiles below offer, or make a new one.
 *
 * While it works the words stay put and the grain runs behind them. They clear
 * once it's done, or stay to be edited if it failed.
 *
 * Always rendered, even with no credentials on the server: a box that says why it's
 * dead beats one that silently isn't there. */
export function AskBox({ enabled, working, failed, onAsk }: Props) {
  const [text, setText] = useState('')
  const asked = useRef(false) // this phone asked, rather than another one
  const prompt = text.trim()
  const off = enabled === false

  useEffect(() => {
    if (working || !asked.current) return
    asked.current = false
    if (!failed) setText('')
  }, [working, failed])

  return (
    <form
      className={working ? 'ask working' : 'ask'}
      aria-busy={working}
      onSubmit={(event) => {
        event.preventDefault()
        if (!prompt || working || off) return
        asked.current = true
        onAsk(prompt)
      }}
    >
      {/* An <input> cannot carry a ::before, so the chamfer keeps its wrapper
          here — the one place the studio's two-element construction survives. */}
      <div className="chamfer ask-field">
        {working && <span className="grain" aria-hidden="true" />}
        <input
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder={off ? 'no AI credentials on the server' : working ? '' : 'a puppy, clock in white'}
          title={off ? 'Set the Cloudflare credentials in .env for panel-api and restart it.' : undefined}
          aria-label="describe a scene"
          enterKeyHint="go"
          autoCapitalize="none"
          maxLength={500}
          disabled={off}
          readOnly={working}
        />
      </div>
      {/* Text, not an arrow glyph — Geist's latin subset has no U+2192. */}
      <button
        type="submit"
        className="chamfer ask-go mono-label"
        disabled={working || off || !prompt}
        aria-label="apply"
      >
        {working ? '···' : 'go'}
      </button>
    </form>
  )
}

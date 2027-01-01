import type { Item } from './api'
import { AskBox } from './components/AskBox'
import { BrightnessSlider } from './components/BrightnessSlider'
import { ColorPicker } from './components/ColorPicker'
import { OffButton } from './components/OffButton'
import { OverlayChip } from './components/OverlayChip'
import { OverlayEditor } from './components/OverlayEditor'
import { MakingTile, SceneButton } from './components/SceneButton'
import { usePanel } from './usePanel'

export function App() {
  const {
    backgrounds,
    overlays,
    background,
    active,
    params,
    color,
    brightness,
    loading,
    error,
    askFailed,
    ai,
    asking,
    note,
    job,
    pickBackground,
    toggleOverlay,
    setOverlayParam,
    pickColor,
    changeBrightness,
    off,
    ask,
    remove,
  } = usePanel()

  const confirmRemove = (name: string) => {
    if (window.confirm(`Delete ${name}? This can't be undone.`)) void remove(name)
  }

  const making = job?.state === 'making'
  const made = backgrounds.filter((b) => b.made)

  const activeOverlays = overlays.filter((o) => active.includes(o.name))

  // Spec-sheet register: what is on the panel, separated the way a part
  // number is. The model's note is prose and stands on its own.
  let status: string
  const failed = job?.state === 'failed'
  if (error) status = error
  else if (loading) status = 'reading panel'
  else if (asking) status = 'thinking'
  else if (making) status = `drawing ${job.name}`
  else if (job && failed) status = `couldn't make ${job.name}: ${job.error}`
  else if (job && !job.shown) status = `${job.name} is saved — tap it below`
  else if (job) status = `${job.name} is made and saved`
  else if (note) status = note
  else if (background) status = [background, ...active].join(' · ')
  else status = 'dark'

  const tile = (b: Item) => (
    <SceneButton
      key={b.name}
      label={b.name}
      emoji={b.emoji}
      active={b.name === background}
      external={b.dynamic}
      onSelect={() => pickBackground(b.name)}
      onRemove={b.made ? () => confirmRemove(b.name) : undefined}
    />
  )

  return (
    <main>
      <div className="strip knurl knurl-strip" aria-hidden="true" />

      <header className="lockup">
        <span className="chamfer mark" aria-hidden="true" />
        <span className="wordmark">delia</span>
        <span className="spec mono-label">128 × 64 · hub75</span>
      </header>

      <AskBox enabled={ai} working={asking || making} failed={askFailed} onAsk={ask} />
      <p className={error || failed ? 'readout error' : 'readout'} role="status">
        {status}
      </p>

      <OffButton isOff={background === null} onSelect={off} />
      <BrightnessSlider value={brightness} onChange={changeBrightness} />

      {(made.length > 0 || making) && (
        <>
          <h2 className="section">
            <span className="mono-label">made</span>
          </h2>
          <div className="grid">
            {making && <MakingTile label={job.name} emoji={job.emoji} />}
            {made.map(tile)}
          </div>
        </>
      )}

      <h2 className="section">
        <span className="mono-label">background</span>
      </h2>
      <div className="grid">
        {backgrounds.filter((b) => !b.made).map(tile)}
        <ColorPicker color={color} active={background === 'color'} onPick={pickColor} />
      </div>

      <h2 className="section">
        <span className="mono-label">overlays</span>
      </h2>
      <div className="chips">
        {overlays.map((o) => (
          <OverlayChip
            key={o.name}
            label={o.name}
            emoji={o.emoji}
            active={active.includes(o.name)}
            external={o.dynamic}
            onToggle={() => toggleOverlay(o.name)}
          />
        ))}
      </div>

      {activeOverlays.length > 0 && (
        <div className="editors">
          {activeOverlays.map((o) => (
            <OverlayEditor
              key={o.name}
              overlay={o}
              values={params[o.name] ?? {}}
              onChange={(key, value) => setOverlayParam(o.name, key, value)}
              onRemove={o.made ? () => confirmRemove(o.name) : undefined}
            />
          ))}
        </div>
      )}
    </main>
  )
}

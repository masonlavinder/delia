type Props = {
  label: string
  emoji: string | null
  active: boolean
  /** Shows live data off the network, so it wears the second hue. */
  external?: boolean
  onSelect: () => void
  /** Present only on backgrounds the ask box made; built-ins can't be deleted. */
  onRemove?: () => void
}

/** Holds a new background's place while it's being made. */
export function MakingTile({ label, emoji }: Pick<Props, 'label' | 'emoji'>) {
  return (
    <div className="chamfer scene making" aria-hidden="true">
      <span className="grain" />
      <span className="emoji">{emoji}</span>
      <span className="mono-label">{label}</span>
    </div>
  )
}

/** One background, as a chamfered tile. The emoji reads first from across a
 * room; the mono label underneath confirms which one it is. */
export function SceneButton({ label, emoji, active, external, onSelect, onRemove }: Props) {
  const className = ['chamfer scene', external && 'external', active && 'active']
    .filter(Boolean)
    .join(' ')
  const tile = (
    <button
      type="button"
      className={className}
      aria-pressed={active}
      onClick={onSelect}
    >
      <span className="emoji" aria-hidden="true">{emoji}</span>
      <span className="mono-label">{label}</span>
    </button>
  )
  if (!onRemove) return tile

  // Side by side in a wrapper: a button can't hold another button.
  return (
    <div className="scene-made">
      {tile}
      <button type="button" className="scene-remove" aria-label={`delete ${label}`} onClick={onRemove}>
        ×
      </button>
    </div>
  )
}

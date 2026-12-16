import { ExternalLink } from 'lucide-react'
import type { KeyboardEvent, MouseEvent } from 'react'
import { useTranslation } from 'react-i18next'
import type { ProviderType } from '../types/api'
import { modelPageUrl } from '../utils/modelLinks'
import './ModelLink.css'

interface ModelLinkProps {
  providerType: string
  modelId: string | null | undefined
  // Set when rendered inside a <button>/<option>-like control: a real <a>
  // can't nest in a button, so a role="link" span opens the page instead.
  insideButton?: boolean
}

// Small "open on the provider's site" icon, put right after a
// "provider/model" label. Renders nothing without a model.
export function ModelLink({ providerType, modelId, insideButton = false }: ModelLinkProps) {
  const { t } = useTranslation()
  const url = modelPageUrl(providerType as ProviderType, modelId)
  if (!url) return null
  const label = t('modelLink.open', { model: modelId })

  if (!insideButton) {
    return (
      <a
        className="model-link"
        href={url}
        target="_blank"
        rel="noopener noreferrer"
        title={label}
        aria-label={label}
        onClick={(event) => event.stopPropagation()}
      >
        <ExternalLink size={12} />
      </a>
    )
  }

  function open(event: MouseEvent | KeyboardEvent) {
    event.stopPropagation()
    event.preventDefault()
    window.open(url!, '_blank', 'noopener,noreferrer')
  }
  return (
    <span
      className="model-link"
      role="link"
      tabIndex={0}
      title={label}
      aria-label={label}
      onClick={open}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') open(event)
      }}
    >
      <ExternalLink size={12} />
    </span>
  )
}

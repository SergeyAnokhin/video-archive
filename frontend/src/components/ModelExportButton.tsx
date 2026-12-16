import { ChevronDown, Download } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { keepInViewport } from '../utils/keepInViewport'

interface ModelExportButtonProps {
  onExport: (includeKeys: boolean) => void
}

// Split button (user request): the main part exports the model list without
// API keys, the arrow opens a one-item menu to export it together with them.
export function ModelExportButton({ onExport }: ModelExportButtonProps) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    function handleMouseDown(event: MouseEvent) {
      if (ref.current && !ref.current.contains(event.target as Node)) setOpen(false)
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', handleMouseDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handleMouseDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [open])

  return (
    <div className="model-export" ref={ref}>
      <button
        type="button"
        className="settings-modal__option model-export__main"
        onClick={() => onExport(false)}
        title={t('providerSettings.exportNoKeysHint')}
      >
        <Download size={14} /> {t('providerSettings.export')}
      </button>
      <button
        type="button"
        className="settings-modal__option model-export__arrow"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={t('providerSettings.exportMore')}
        onClick={() => setOpen((current) => !current)}
      >
        <ChevronDown size={14} />
      </button>
      {open && (
        <div className="model-export__menu" role="menu" ref={keepInViewport}>
          <button
            type="button"
            role="menuitem"
            className="model-export__item"
            onClick={() => {
              setOpen(false)
              onExport(true)
            }}
          >
            {t('providerSettings.exportWithKeys')}
          </button>
        </div>
      )}
    </div>
  )
}

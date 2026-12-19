import { Copy, HardDrive, Maximize2, Minimize2 } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useMediaFit } from '../context/MediaFitContext'
import { withHotkey } from '../utils/hotkeys'

interface NavToolsProps {
  onOpenDuplicates: () => void
  onOpenLargestFiles: () => void
}

// Service buttons in a compact icon row above the folder tree in the nav
// drawer (they used to sit in the top bar, which gets crowded on phones):
// open the duplicates (comparison) and largest-files (disk usage) screens and switch whole-frame vs
// filled-frame pictures. The hide/show-previews eye stays in the top bar.
export function NavTools({ onOpenDuplicates, onOpenLargestFiles }: NavToolsProps) {
  const { t } = useTranslation()
  const { previewFill, playerFill, playerActive, toggle: toggleMediaFit } = useMediaFit()
  const fill = playerActive ? playerFill : previewFill

  return (
    <div className="app-nav__tools">
      <button
        type="button"
        className="top-bar__icon-btn"
        aria-label={t('topBar.duplicates')}
        title={withHotkey(t('hint.duplicates'), 'duplicates')}
        onClick={onOpenDuplicates}
      >
        <Copy size={20} />
      </button>
      <button
        type="button"
        className="top-bar__icon-btn"
        aria-label={t('topBar.largestFiles')}
        title={withHotkey(t('hint.largestFiles'), 'largestFiles')}
        onClick={onOpenLargestFiles}
      >
        <HardDrive size={20} />
      </button>
      <button
        type="button"
        className="top-bar__icon-btn"
        aria-pressed={fill}
        aria-label={t(fill ? 'sidebar.mediaFitFill' : 'sidebar.mediaFitFit')}
        title={withHotkey(t('hint.mediaFit'), 'mediaFit')}
        onClick={toggleMediaFit}
      >
        {fill ? <Minimize2 size={20} /> : <Maximize2 size={20} />}
      </button>
    </div>
  )
}

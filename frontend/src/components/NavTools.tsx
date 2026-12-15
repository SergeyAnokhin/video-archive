import { Copy, Eye, EyeOff, Maximize2, Minimize2 } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useMediaFit } from '../context/MediaFitContext'
import { usePreviewVisibility } from '../context/PreviewVisibilityContext'
import { withHotkey } from '../utils/hotkeys'

interface NavToolsProps {
  onOpenDuplicates: () => void
}

// Service buttons above the folder tree in the nav drawer (they used to sit in
// the top bar, which gets crowded on phones): hide/show grid previews, switch
// whole-frame vs filled-frame pictures, open the duplicates (comparison) screen.
export function NavTools({ onOpenDuplicates }: NavToolsProps) {
  const { t } = useTranslation()
  const { previewsVisible, toggle: togglePreviews } = usePreviewVisibility()
  const { fill, toggle: toggleMediaFit } = useMediaFit()

  return (
    <div className="app-nav__tools">
      <button
        type="button"
        className="app-nav__tool"
        title={withHotkey(t('hint.duplicates'), 'duplicates')}
        onClick={onOpenDuplicates}
      >
        <Copy size={18} />
        <span>{t('topBar.duplicates')}</span>
      </button>
      <button
        type="button"
        className="app-nav__tool"
        title={withHotkey(previewsVisible ? t('hint.hidePreviews') : t('hint.showPreviews'), 'togglePreviews')}
        onClick={togglePreviews}
      >
        {previewsVisible ? <Eye size={18} /> : <EyeOff size={18} />}
        <span>{t(previewsVisible ? 'topBar.hidePreviews' : 'topBar.showPreviews')}</span>
      </button>
      <button
        type="button"
        className="app-nav__tool"
        title={withHotkey(t('hint.mediaFit'), 'mediaFit')}
        onClick={toggleMediaFit}
      >
        {fill ? <Minimize2 size={18} /> : <Maximize2 size={18} />}
        <span>{t(fill ? 'sidebar.mediaFitFill' : 'sidebar.mediaFitFit')}</span>
      </button>
    </div>
  )
}

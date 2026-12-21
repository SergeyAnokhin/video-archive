import { useTranslation } from 'react-i18next'
import type { ExecutionTarget } from '../hooks/useExecutionTarget'

interface ExecutionTargetSelectProps {
  value: ExecutionTarget
  onChange: (value: ExecutionTarget) => void
}

/** "Where to convert" picker shown in the convert/tune dialogs; the caller
 * renders it only when a remote worker is enabled. */
export function ExecutionTargetSelect({ value, onChange }: ExecutionTargetSelectProps) {
  const { t } = useTranslation()
  return (
    <label className="convert-dialog__label">
      {t('executionTarget.label')}
      <select
        className="convert-dialog__input"
        value={value}
        onChange={(event) => onChange(event.target.value as ExecutionTarget)}
      >
        <option value="auto">{t('executionTarget.auto')}</option>
        <option value="local">{t('executionTarget.local')}</option>
        <option value="remote">{t('executionTarget.remote')}</option>
      </select>
    </label>
  )
}

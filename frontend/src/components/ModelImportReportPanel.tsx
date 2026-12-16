import { useTranslation } from 'react-i18next'
import type { ModelImportReport, ModelPriceChange } from '../types/api'
import { ModelLink } from './ModelLink'
import './ModelImportReportPanel.css'

function rate(value: number | undefined): string {
  return value == null ? '—' : `$${value}`
}

function PriceLine({ change }: { change: ModelPriceChange }) {
  const hasOld = change.old_input_per_million != null
  return (
    <li>
      <span className="model-import-report__model">
        {change.provider_type}/{change.model_name}
        <ModelLink providerType={change.provider_type} modelId={change.model_name} />
      </span>{' '}
      {hasOld && (
        <span className="model-import-report__old">
          {rate(change.old_input_per_million)} / {rate(change.old_output_per_million)} →{' '}
        </span>
      )}
      <span className="model-import-report__new">
        {rate(change.input_per_million)} / {rate(change.output_per_million)}
      </span>
    </li>
  )
}

// What the last model-list import changed (user request): new models and
// price changes with old → new rates, plus what was deliberately left alone.
export function ModelImportReportPanel({ report }: { report: ModelImportReport }) {
  const { t } = useTranslation()
  const untouched =
    report.entries_added.length === 0 && report.prices_added.length === 0 && report.prices_changed.length === 0

  return (
    <details className="model-import-report" open>
      <summary>
        {t('modelImport.title')} · {new Date(report.imported_at).toLocaleString()}
      </summary>

      {untouched && <p className="settings-modal__hint">✅ {t('modelImport.nothingChanged')}</p>}

      {report.entries_added.length > 0 && (
        <>
          <p className="model-import-report__heading">🆕 {t('modelImport.newModels', { count: report.entries_added.length })}</p>
          <ul>
            {report.entries_added.map((entry) => (
              <li key={`${entry.provider_type}/${entry.vision_model}/${entry.display_name}`}>
                <span className="model-import-report__model">
                  {entry.provider_type}/{entry.vision_model ?? '?'}
                  <ModelLink providerType={entry.provider_type} modelId={entry.vision_model} />
                </span>
              </li>
            ))}
          </ul>
        </>
      )}

      {report.prices_added.length > 0 && (
        <>
          <p className="model-import-report__heading">💲 {t('modelImport.newPrices', { count: report.prices_added.length })}</p>
          <ul>
            {report.prices_added.map((change) => (
              <PriceLine key={`${change.provider_type}/${change.model_name}`} change={change} />
            ))}
          </ul>
        </>
      )}

      {report.prices_changed.length > 0 && (
        <>
          <p className="model-import-report__heading">📈 {t('modelImport.changedPrices', { count: report.prices_changed.length })}</p>
          <ul>
            {report.prices_changed.map((change) => (
              <PriceLine key={`${change.provider_type}/${change.model_name}`} change={change} />
            ))}
          </ul>
        </>
      )}

      <p className="settings-modal__hint">
        {t('modelImport.summary', {
          existing: report.entries_existing,
          unchanged: report.prices_unchanged,
          stars: report.stars_set,
          starsKept: report.stars_kept_local,
        })}
        {report.entries_skipped > 0 && ` ${t('modelImport.skipped', { count: report.entries_skipped })}`}
        {report.keys_set.length > 0 && ` 🔑 ${t('modelImport.keysSet', { providers: report.keys_set.join(', ') })}`}
      </p>
    </details>
  )
}

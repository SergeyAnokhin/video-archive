import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { tryApi } from '../api/client'
import type { ModelStats } from '../types/api'
import { ModelLink } from './ModelLink'

function percent(part: number, whole: number): string | null {
  return whole > 0 ? `${Math.round((part / whole) * 100)}%` : null
}

// Side-by-side comparison of every model that has been run through Tag Lab or
// the player's quick AI tagging (user request): the same signals Tag Lab's
// model picker shows per model, in one table. "Kept" is the share of the
// tags a model suggested that were still on the file after the user's edits.
export function ModelStatsTable() {
  const { t } = useTranslation()
  const [ratings, setRatings] = useState<ModelStats[] | null>(null)

  useEffect(() => {
    void tryApi<{ ratings: ModelStats[] }>('/api/settings/model-ratings').then((data) =>
      setRatings(data?.ratings ?? []),
    )
  }, [])

  if (ratings === null) {
    return null
  }
  const rows = [...ratings].sort((a, b) => b.runs_total + b.bench_files - (a.runs_total + a.bench_files))
  const dash = t('tagging.modelStatsNone')

  return (
    <>
      <h4 className="settings-modal__subheading">{t('tagging.modelStatsTitle')}</h4>
      <p className="settings-modal__hint">{t('tagging.modelStatsHint')}</p>
      {rows.length === 0 ? (
        <p className="settings-modal__hint">{t('tagging.modelStatsEmpty')}</p>
      ) : (
        <div className="provider-usage-table__wrap">
          <table className="provider-usage-table">
            <thead>
              <tr>
                <th>{t('tagging.modelStatsModel')}</th>
                <th>{t('tagging.modelStatsRuns')}</th>
                <th title={t('tagLab.statsUnchangedTooltip')}>{t('tagging.modelStatsUnchanged')}</th>
                <th>{t('tagging.modelStatsKept')}</th>
                <th>{t('tagging.modelStatsRemoved')}</th>
                <th>{t('tagging.modelStatsAdded')}</th>
                <th title={t('tagging.modelStatsKeptShareTooltip')}>{t('tagging.modelStatsKeptShare')}</th>
                <th>{t('tagging.modelStatsVotes')}</th>
                <th title={t('tagging.modelStatsBenchTooltip')}>{t('tagging.modelStatsBench')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={`${row.provider_type}-${row.model_name}`}>
                  <td className="provider-usage-table__model">
                    {t(`providers.${row.provider_type}`)} · {row.model_name ?? dash}
                    <ModelLink providerType={row.provider_type} modelId={row.model_name} />
                  </td>
                  <td>{row.runs_total}</td>
                  <td>{percent(row.applied_unchanged_count, row.runs_total) ?? dash}</td>
                  <td>{row.tags_kept}</td>
                  <td>{row.tags_removed}</td>
                  <td>{row.tags_added}</td>
                  <td>{percent(row.tags_kept, row.tags_kept + row.tags_removed) ?? dash}</td>
                  <td>{row.likes + row.dislikes > 0 ? `👍 ${row.likes} · 👎 ${row.dislikes}` : dash}</td>
                  <td>{row.bench_f1 != null ? `🎯 ${Math.round(row.bench_f1 * 100)}% (${row.bench_files})` : dash}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  )
}

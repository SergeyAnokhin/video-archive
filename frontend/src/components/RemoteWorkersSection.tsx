import { Plug, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError } from '../api/client'
import type { RemoteWorker, RemoteWorkerCheck } from '../types/api'
import './RemoteWorkersSection.css'

type CheckState = RemoteWorkerCheck | 'checking' | undefined

const STATE_ICON: Record<string, string> = {
  online: '🟢',
  unreachable: '🔴',
  unauthorized: '🔒',
  forbidden: '⛔',
  incompatible: '⚠️',
  error: '❌',
}

/** The row's lamp: green only when the worker answers *and* serves this source's folder. */
function lamp(check: CheckState): string {
  if (!check || check === 'checking') return '⏳'
  if (check.state === 'online' && check.root && (check.root.state === 'mismatch' || check.root.state === 'missing')) {
    return '🟡'
  }
  return STATE_ICON[check.state] ?? '❔'
}

function RootLine({ check }: { check: RemoteWorkerCheck }) {
  const { t } = useTranslation()
  if (!check.root) return null
  const key = { ok: 'rootOk', mismatch: 'rootMismatch', missing: 'rootMissing', unchecked: 'rootUnchecked', error: 'rootError' }[
    check.root.state
  ]
  return <p className="settings-modal__hint">{t(`remoteWorkers.${key}`)}</p>
}

function Details({ check }: { check: RemoteWorkerCheck }) {
  const { t } = useTranslation()
  const info = check.info
  if (!info) return null
  const mark = (value: boolean | undefined) => (value ? '✅' : '❌')
  return (
    <>
      <p className="settings-modal__hint">
        {t('remoteWorkers.details', {
          cpus: info.cpu_count ?? '?',
          platform: info.platform ?? '?',
          qsv: mark(info.hardware_accel?.qsv),
          vaapi: mark(info.hardware_accel?.vaapi),
          latency: check.latency_ms ?? '?',
        })}
      </p>
      {(info.running > 0 || info.queued > 0) && (
        <p className="settings-modal__hint">
          {t('remoteWorkers.busy', { running: info.running, max: info.max_tasks, queued: info.queued })}
        </p>
      )}
    </>
  )
}

function CheckSummary({ check }: { check: RemoteWorkerCheck }) {
  const { t } = useTranslation()
  return (
    <>
      <p className={`settings-modal__hint${check.state === 'online' ? '' : ' settings-modal__hint--error'}`}>
        {STATE_ICON[check.state] ?? '❔'} {t(`remoteWorkers.state.${check.state}`)}
        {check.message ? ` — ${check.message}` : ''}
      </p>
      {check.state === 'forbidden' && <p className="settings-modal__hint">{t('remoteWorkers.forbiddenHint')}</p>}
      <Details check={check} />
      <RootLine check={check} />
    </>
  )
}

export function RemoteWorkersSection() {
  const { t } = useTranslation()
  const [workers, setWorkers] = useState<RemoteWorker[]>([])
  const [checks, setChecks] = useState<Record<string, CheckState>>({})
  const [draft, setDraft] = useState({ name: '', url: '', token: '' })
  const [draftCheck, setDraftCheck] = useState<CheckState>()
  const [error, setError] = useState<string | null>(null)
  const [tokenEdits, setTokenEdits] = useState<Record<string, string>>({})

  const checkWorker = useCallback(async (id: string) => {
    setChecks((prev) => ({ ...prev, [id]: 'checking' }))
    try {
      const result = await api<RemoteWorkerCheck>(`/api/remote-workers/${id}/check`, { method: 'POST' })
      setChecks((prev) => ({ ...prev, [id]: result }))
    } catch {
      setChecks((prev) => ({ ...prev, [id]: undefined }))
    }
  }, [])

  const load = useCallback(async () => {
    try {
      const list = await api<RemoteWorker[]>('/api/remote-workers')
      setWorkers(list)
      list.forEach((worker) => void checkWorker(worker.id))
    } catch {
      /* the section simply stays empty while the backend is unreachable */
    }
  }, [checkWorker])

  useEffect(() => {
    void load()
  }, [load])

  async function update(id: string, patch: { enabled?: boolean; token?: string }) {
    setError(null)
    try {
      const saved = await api<RemoteWorker>(`/api/remote-workers/${id}`, { method: 'PUT', body: patch })
      setWorkers((prev) => prev.map((worker) => (worker.id === id ? saved : worker)))
      if (patch.token !== undefined) {
        setTokenEdits((prev) => ({ ...prev, [id]: '' }))
        void checkWorker(id)
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t('remoteWorkers.saveFailed'))
    }
  }

  async function remove(id: string) {
    setError(null)
    try {
      await api(`/api/remote-workers/${id}`, { method: 'DELETE' })
      setWorkers((prev) => prev.filter((worker) => worker.id !== id))
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t('remoteWorkers.saveFailed'))
    }
  }

  async function checkDraft() {
    setDraftCheck('checking')
    try {
      setDraftCheck(
        await api<RemoteWorkerCheck>('/api/remote-workers/check', {
          method: 'POST',
          body: { url: draft.url, token: draft.token },
        }),
      )
    } catch {
      setDraftCheck(undefined)
    }
  }

  async function add() {
    setError(null)
    try {
      const created = await api<RemoteWorker>('/api/remote-workers', { method: 'POST', body: { ...draft, enabled: true } })
      setWorkers((prev) => [...prev, created])
      setDraft({ name: '', url: '', token: '' })
      setDraftCheck(undefined)
      void checkWorker(created.id)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t('remoteWorkers.saveFailed'))
    }
  }

  const canSubmit = draft.name.trim() !== '' && draft.url.trim() !== '' && draft.token.trim() !== ''

  return (
    <section className="settings-modal__section">
      <h3 className="settings-modal__section-title">🖥️ {t('remoteWorkers.title')}</h3>
      <p className="settings-modal__hint">{t('remoteWorkers.hint')}</p>
      <p className="settings-modal__hint">{t('remoteWorkers.usedFor')}</p>
      <p className="settings-modal__hint">{t('remoteWorkers.parallelHint')}</p>

      <details className="remote-workers__setup">
        <summary>{t('remoteWorkers.setupTitle')}</summary>
        <p className="settings-modal__hint">{t('remoteWorkers.setupSteps')}</p>
        <pre className="remote-workers__command">{t('remoteWorkers.setupCommand')}</pre>
        <p className="settings-modal__hint">{t('remoteWorkers.setupAfter')}</p>
      </details>

      {error && <p className="settings-modal__hint settings-modal__hint--error">{error}</p>}
      {workers.length === 0 && <p className="settings-modal__hint">{t('remoteWorkers.empty')}</p>}

      {workers.map((worker) => {
        const check = checks[worker.id]
        return (
          <div key={worker.id} className="remote-workers__row">
            <div className="remote-workers__head">
              <strong>
                {lamp(check)} {worker.name}
              </strong>
              <span className="remote-workers__url">{worker.url}</span>
              <span className="remote-workers__actions">
                <button
                  type="button"
                  className="settings-modal__option settings-modal__option--icon"
                  title={t('remoteWorkers.checkAgain')}
                  aria-label={t('remoteWorkers.checkAgain')}
                  onClick={() => void checkWorker(worker.id)}
                  disabled={check === 'checking'}
                >
                  <RefreshCw size={14} />
                </button>
                <button
                  type="button"
                  className="settings-modal__option settings-modal__option--icon"
                  title={t('remoteWorkers.delete')}
                  aria-label={t('remoteWorkers.delete')}
                  onClick={() => void remove(worker.id)}
                >
                  <Trash2 size={14} />
                </button>
              </span>
            </div>
            <label className="remote-workers__toggle">
              <input
                type="checkbox"
                checked={worker.enabled}
                onChange={(event) => void update(worker.id, { enabled: event.target.checked })}
              />{' '}
              {t('remoteWorkers.enabled')}
            </label>
            {check === 'checking' && <p className="settings-modal__hint">{t('remoteWorkers.checking')}</p>}
            {check && check !== 'checking' && <CheckSummary check={check} />}
            {check && check !== 'checking' && check.state === 'unauthorized' && (
              <div className="remote-workers__token-edit">
                <input
                  className="settings-modal__input"
                  type="password"
                  autoComplete="off"
                  placeholder={t('remoteWorkers.newToken')}
                  value={tokenEdits[worker.id] ?? ''}
                  onChange={(event) => setTokenEdits((prev) => ({ ...prev, [worker.id]: event.target.value }))}
                />
                <button
                  type="button"
                  className="settings-modal__option"
                  disabled={!(tokenEdits[worker.id] ?? '').trim()}
                  onClick={() => void update(worker.id, { token: tokenEdits[worker.id] })}
                >
                  {t('remoteWorkers.check')}
                </button>
              </div>
            )}
          </div>
        )
      })}

      <div className="remote-workers__add">
        <label className="settings-modal__label">
          {t('remoteWorkers.name')}
          <input
            className="settings-modal__input"
            value={draft.name}
            onChange={(event) => setDraft({ ...draft, name: event.target.value })}
          />
        </label>
        <label className="settings-modal__label">
          {t('remoteWorkers.address')}
          <input
            className="settings-modal__input"
            placeholder={t('remoteWorkers.addressPlaceholder')}
            value={draft.url}
            onChange={(event) => setDraft({ ...draft, url: event.target.value })}
          />
        </label>
        <label className="settings-modal__label">
          {t('remoteWorkers.token')}
          <input
            className="settings-modal__input"
            type="password"
            autoComplete="off"
            placeholder={t('remoteWorkers.tokenPlaceholder')}
            value={draft.token}
            onChange={(event) => setDraft({ ...draft, token: event.target.value })}
          />
        </label>
        <div className="settings-modal__actions">
          <button
            type="button"
            className="settings-modal__option"
            disabled={draftCheck === 'checking' || draft.url.trim() === '' || draft.token.trim() === ''}
            onClick={() => void checkDraft()}
          >
            <Plug size={14} /> {draftCheck === 'checking' ? t('remoteWorkers.checking') : t('remoteWorkers.check')}
          </button>
          <button type="button" className="settings-modal__option" disabled={!canSubmit} onClick={() => void add()}>
            <Plus size={14} /> {t('remoteWorkers.add')}
          </button>
        </div>
        {draftCheck && draftCheck !== 'checking' && <CheckSummary check={draftCheck} />}
      </div>
    </section>
  )
}

import { Copy, Pencil, Plus, Save, Star, Trash2, X } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, tryApi } from '../api/client'
import { useImageProfiles } from '../hooks/useImageProfiles'
import type { ImageProfile } from '../types/api'

type ProfileFormValue = ImageProfile | 'new' | null

// Settings → Profiles tab, below the video conversion profiles: saved photo
// recompression parameter sets (see backend/app/image_profiles.py).
export function ImageProfilesSection() {
  const { t } = useTranslation()
  const { profiles, refresh } = useImageProfiles()
  const [editing, setEditing] = useState<ProfileFormValue>(null)
  const [busyId, setBusyId] = useState<string | null>(null)

  async function runBusy(id: string, action: () => Promise<unknown>) {
    setBusyId(id)
    try {
      await action()
      await refresh()
    } finally {
      setBusyId(null)
    }
  }

  function handleDuplicate(profile: ImageProfile) {
    setEditing({
      ...profile,
      id: '',
      name: t('imageProfiles.duplicateName', { name: profile.name }),
      is_default: false,
    })
  }

  return (
    <section className="settings-modal__section">
      <h3 className="settings-modal__section-title">{t('imageProfiles.title')}</h3>
      <p className="settings-modal__hint">{t('imageProfiles.hint')}</p>

      {profiles.length === 0 && <p className="settings-modal__hint">{t('imageProfiles.empty')}</p>}

      {profiles.map((profile) => (
        <div key={profile.id} className="conversion-profile-row">
          <div>
            <span className="settings-modal__field-label">{profile.name}</span>
            {profile.is_default && (
              <span className="conversion-profile-row__badge">{t('imageProfiles.default')}</span>
            )}
            <p className="settings-modal__hint">
              {t('imageProfiles.summary', {
                quality: profile.quality,
                dimension: profile.max_dimension ? `${profile.max_dimension}px` : t('imageProfiles.noResize'),
              })}
            </p>
          </div>
          <div className="settings-modal__actions">
            {!profile.is_default && (
              <button
                type="button"
                className="settings-modal__option settings-modal__option--icon"
                onClick={() =>
                  void runBusy(profile.id, () =>
                    tryApi(`/api/image-profiles/${profile.id}`, {
                      method: 'PUT',
                      body: { ...profile, is_default: true },
                    }),
                  )
                }
                disabled={busyId === profile.id}
                aria-label={t('imageProfiles.markDefault')}
                title={t('imageProfiles.markDefault')}
              >
                <Star size={14} />
              </button>
            )}
            <button
              type="button"
              className="settings-modal__option settings-modal__option--icon"
              onClick={() => setEditing(profile)}
              aria-label={t('imageProfiles.edit')}
              title={t('imageProfiles.edit')}
            >
              <Pencil size={14} />
            </button>
            <button
              type="button"
              className="settings-modal__option settings-modal__option--icon"
              onClick={() => handleDuplicate(profile)}
              aria-label={t('imageProfiles.duplicate')}
              title={t('imageProfiles.duplicate')}
            >
              <Copy size={14} />
            </button>
            <button
              type="button"
              className="settings-modal__option settings-modal__option--icon"
              onClick={() =>
                void runBusy(profile.id, () => tryApi(`/api/image-profiles/${profile.id}`, { method: 'DELETE' }))
              }
              disabled={busyId === profile.id}
              aria-label={t('imageProfiles.delete')}
              title={t('imageProfiles.delete')}
            >
              <Trash2 size={14} />
            </button>
          </div>
        </div>
      ))}

      {editing === null ? (
        <div className="settings-modal__actions">
          <button type="button" className="settings-modal__option" onClick={() => setEditing('new')}>
            <Plus size={14} /> {t('imageProfiles.add')}
          </button>
        </div>
      ) : (
        <ImageProfileForm
          initial={editing === 'new' ? null : editing}
          onCancel={() => setEditing(null)}
          onSaved={async () => {
            setEditing(null)
            await refresh()
          }}
        />
      )}
    </section>
  )
}

interface ImageProfileFormProps {
  initial: ImageProfile | null
  onCancel: () => void
  onSaved: () => Promise<void>
}

function ImageProfileForm({ initial, onCancel, onSaved }: ImageProfileFormProps) {
  const { t } = useTranslation()
  const [name, setName] = useState(initial?.name ?? '')
  const [maxDimension, setMaxDimension] = useState(initial?.max_dimension?.toString() ?? '')
  const [quality, setQuality] = useState(initial?.quality?.toString() ?? '82')
  const [progressive, setProgressive] = useState(initial?.progressive ?? true)
  const [isDefault, setIsDefault] = useState(initial?.is_default ?? false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleSave() {
    setSaving(true)
    setError(null)
    try {
      const editingExisting = Boolean(initial && initial.id)
      await api(editingExisting ? `/api/image-profiles/${initial!.id}` : '/api/image-profiles', {
        method: editingExisting ? 'PUT' : 'POST',
        body: {
          name,
          max_dimension: maxDimension ? Number(maxDimension) : null,
          quality: Number(quality),
          progressive,
          is_default: isDefault,
        },
      })
      await onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="conversion-profile-form">
      <label className="settings-modal__label">
        {t('imageProfiles.name')}
        <input className="settings-modal__input" value={name} onChange={(event) => setName(event.target.value)} />
      </label>

      <div className="settings-modal__row">
        <label className="settings-modal__label">
          {t('imageProfiles.maxDimension')}
          <input
            className="settings-modal__input"
            type="number"
            min={16}
            value={maxDimension}
            onChange={(event) => setMaxDimension(event.target.value)}
            placeholder={t('imageProfiles.noResize')}
          />
        </label>
        <label className="settings-modal__label">
          {t('imageProfiles.quality')}
          <input
            className="settings-modal__input"
            type="number"
            min={1}
            max={100}
            value={quality}
            onChange={(event) => setQuality(event.target.value)}
          />
        </label>
      </div>

      <label className="settings-modal__field">
        <span className="settings-modal__field-label">{t('imageProfiles.progressive')}</span>
        <input type="checkbox" checked={progressive} onChange={(event) => setProgressive(event.target.checked)} />
      </label>

      <label className="settings-modal__field">
        <span className="settings-modal__field-label">{t('imageProfiles.markDefault')}</span>
        <input type="checkbox" checked={isDefault} onChange={(event) => setIsDefault(event.target.checked)} />
      </label>

      {error && <p className="settings-modal__hint settings-modal__hint--error">{error}</p>}

      <div className="settings-modal__actions">
        <button type="button" className="settings-modal__option" onClick={handleSave} disabled={saving || !name}>
          <Save size={14} /> {t('imageProfiles.save')}
        </button>
        <button type="button" className="settings-modal__option" onClick={onCancel}>
          <X size={14} /> {t('settings.cancel')}
        </button>
      </div>
    </div>
  )
}

// @vitest-environment jsdom
//
// The gate must hold the app back (children NOT mounted, so providers don't
// fetch once against a dead backend) until `/api/health` first answers, keep
// retrying on its own, and then mount the children.
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { BackendGate } from './BackendGate'
import * as apiClient from '../api/client'

vi.mock('../api/client', () => ({ api: vi.fn() }))
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }))
const mockedApi = vi.mocked(apiClient.api)

afterEach(() => {
  cleanup()
  mockedApi.mockReset()
})

describe('BackendGate', () => {
  it('mounts children right away when the backend is already up', async () => {
    mockedApi.mockResolvedValue({ status: 'ok' })
    render(<BackendGate><div>app</div></BackendGate>)
    await waitFor(() => expect(screen.getByText('app')).toBeTruthy())
  })

  it('shows the waiting screen, retries, and mounts children once health answers', async () => {
    mockedApi
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValue({ status: 'ok' })
    render(<BackendGate><div>app</div></BackendGate>)

    expect(screen.getByText('backendGate.title')).toBeTruthy()
    expect(screen.queryByText('app')).toBeNull()

    await waitFor(() => expect(screen.getByText('app')).toBeTruthy(), { timeout: 4000 })
    expect(mockedApi).toHaveBeenCalledTimes(2)
    expect(screen.queryByText('backendGate.title')).toBeNull()
  })
})

// @vitest-environment jsdom
//
// "Open on the provider's site" icon next to a provider/model label: a real
// new-tab anchor normally, a role="link" span inside buttons (no nested
// interactive elements), and nothing without a model.
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import { ModelLink } from './ModelLink'

describe('ModelLink', () => {
  afterEach(cleanup)

  it('renders a new-tab anchor to the model page', () => {
    render(<ModelLink providerType="openrouter" modelId="google/gemini-2.5-flash" />)
    const link = screen.getByRole('link')
    expect(link.getAttribute('href')).toBe('https://openrouter.ai/google/gemini-2.5-flash')
    expect(link.getAttribute('target')).toBe('_blank')
    expect(link.getAttribute('rel')).toContain('noopener')
  })

  it('renders nothing without a model', () => {
    const { container } = render(<ModelLink providerType="gemini" modelId={null} />)
    expect(container.firstChild).toBeNull()
  })

  it('inside a button opens the page without triggering the button', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    const onButton = vi.fn()
    render(
      <button type="button" onClick={onButton}>
        <ModelLink providerType="gemini" modelId="gemini-2.5-flash" insideButton />
      </button>,
    )
    fireEvent.click(screen.getByRole('link'))
    expect(open).toHaveBeenCalledWith('https://ai.google.dev/gemini-api/docs/models/gemini-2.5-flash', '_blank', 'noopener,noreferrer')
    expect(onButton).not.toHaveBeenCalled()
    open.mockRestore()
  })
})

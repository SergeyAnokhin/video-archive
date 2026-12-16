// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import { LargestToolbar } from './LargestToolbar'

afterEach(cleanup)

function setup(onChange = vi.fn()) {
  render(
    <LargestToolbar
      mode={{ kind: 'all', limit: 50 }}
      totals={{ count: 1234, sizeBytes: 5 * 1024 * 1024 }}
      onChange={onChange}
      onRefresh={() => undefined}
      onClose={() => undefined}
    />,
  )
  return onChange
}

describe('LargestToolbar', () => {
  it('changes the type and the top-N independently, keeping the other', () => {
    const onChange = setup()
    const [kind, top] = screen.getAllByRole('combobox')
    fireEvent.change(kind, { target: { value: 'video' } })
    expect(onChange).toHaveBeenLastCalledWith({ kind: 'video', limit: 50 })
    fireEvent.change(top, { target: { value: '10' } })
    expect(onChange).toHaveBeenLastCalledWith({ kind: 'all', limit: 10 })
  })

  it('offers 10 / 50 / 100 among the top sizes and shows the source totals', () => {
    setup()
    const top = screen.getAllByRole('combobox')[1]
    const values = [...top.querySelectorAll('option')].map((option) => option.value)
    expect(values).toEqual(expect.arrayContaining(['10', '50', '100']))
    expect(screen.getByText(/1234/)).toBeTruthy()
  })
})

// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { clearListState } from '@/lib/listState';

import { ListScrollArea } from './ListScrollArea';

const scrollTo = vi.fn();

const mount = (ready = true) =>
  render(
    <MemoryRouter initialEntries={['/list?page=2']}>
      <ListScrollArea ready={ready}>
        <div style={{ height: 2000 }}>rows</div>
      </ListScrollArea>
    </MemoryRouter>,
  );

const scroller = (container: HTMLElement) => container.querySelector('[data-slot="list-scroll-area"]') as HTMLElement;

function scrollScroller(el: HTMLElement, top: number) {
  Object.defineProperty(el, 'scrollTop', { value: top, configurable: true });
  fireEvent.scroll(el);
}

describe('ListScrollArea', () => {
  beforeEach(() => {
    HTMLElement.prototype.scrollTo = scrollTo as unknown as HTMLElement['scrollTo'];
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      cb(0);
      return 1;
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    scrollTo.mockReset();
    clearListState();
  });

  it('shows Back to top once scrolled down and scrolls its own region back up', () => {
    const { container } = mount();
    expect(screen.queryByRole('button', { name: 'Back to top' })).not.toBeInTheDocument();

    scrollScroller(scroller(container), 400);
    fireEvent.click(screen.getByRole('button', { name: 'Back to top' }));
    expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: 'smooth' });

    scrollScroller(scroller(container), 0);
    expect(screen.queryByRole('button', { name: 'Back to top' })).not.toBeInTheDocument();
  });

  it('restores the remembered offset of its own region, not the window', () => {
    const windowScrollTo = vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
    const first = mount();
    scrollScroller(scroller(first.container), 640);
    first.unmount();

    mount();
    expect(scrollTo).toHaveBeenCalledWith(0, 640);
    expect(windowScrollTo).not.toHaveBeenCalled();
  });
});

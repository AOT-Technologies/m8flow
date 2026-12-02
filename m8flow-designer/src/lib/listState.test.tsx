import { act, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { clearListState, useListParams, useRestoreScroll } from './listState';

let api: ReturnType<typeof useListParams>;

function Probe({ keep, ready = false }: { keep?: string[]; ready?: boolean }) {
  api = useListParams({ keep });
  useRestoreScroll(ready);
  const { search } = useLocation();
  return <output data-testid="search">{search}</output>;
}

const mount = (url: string, props: { keep?: string[]; ready?: boolean } = {}) =>
  render(
    <MemoryRouter initialEntries={[url]}>
      <Probe {...props} />
    </MemoryRouter>,
  );

const search = () => screen.getByTestId('search').textContent;

describe('useListParams', () => {
  afterEach(() => vi.restoreAllMocks());

  it('restores the remembered query on a bare-path arrival, and Clear keeps navigation keys', async () => {
    const first = mount('/list?tab=events&search=abc&page=3');
    first.unmount();

    mount('/list', { keep: ['tab'] });
    expect(await screen.findByText('?tab=events&search=abc&page=3')).toBeInTheDocument();
    expect(api.isFiltered).toBe(true);

    act(() => api.clear());
    expect(search()).toBe('?tab=events');
    expect(api.isFiltered).toBe(false);
  });

  it('a filter change drops the page, a page change keeps the filters', () => {
    mount('/list?status=error&page=4');
    act(() => api.update({ search: 'x' }));
    expect(search()).toBe('?status=error&search=x');
    act(() => api.setPage(2));
    expect(search()).toBe('?status=error&search=x&page=2');
    act(() => api.setPage(1));
    expect(search()).toBe('?status=error&search=x');
  });

  it('restores on a path change when the router reuses the same instance, and Clear still sticks', async () => {
    mount('/items/2?search=two').unmount();
    let navigate!: ReturnType<typeof useNavigate>;
    function Nav() {
      navigate = useNavigate();
      return null;
    }
    render(
      <MemoryRouter initialEntries={['/items/1']}>
        <Nav />
        <Routes>
          <Route path="/items/:id" element={<Probe />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(search()).toBe('');

    await act(() => navigate('/items/2'));
    expect(await screen.findByText('?search=two')).toBeInTheDocument();

    act(() => api.clear());
    expect(search()).toBe('');
  });

  it('clearListState forgets every remembered view', () => {
    mount('/list?search=abc').unmount();
    clearListState();
    mount('/list');
    expect(search()).toBe('');
  });

  it('ignores a SecurityError when access to sessionStorage itself is blocked', () => {
    vi.spyOn(window, 'sessionStorage', 'get').mockImplementation(() => {
      throw new DOMException('Storage is blocked', 'SecurityError');
    });
    expect(() => clearListState()).not.toThrow();
  });

  it.each(['?tab=groups&search=x', '?tab=groups&page=3'])(
    'clears list state while preserving the tab for %s', (query) => {
      mount(`/list${query}`, { keep: ['tab'] });
      expect(api.isFiltered).toBe(true);
      act(() => api.clear());
      expect(search()).toBe('?tab=groups');
      expect(api.isFiltered).toBe(false);
    },
  );

  it('restores the saved scroll offset once the list is ready', () => {
    const scrollTo = vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      cb(0);
      return 0;
    });
    const view = mount('/list?page=2');
    Object.defineProperty(window, 'scrollY', { value: 840, configurable: true });
    window.dispatchEvent(new Event('scroll'));
    view.unmount();

    const again = mount('/list?page=2');
    expect(scrollTo).not.toHaveBeenCalled();
    again.rerender(
      <MemoryRouter initialEntries={['/list?page=2']}>
        <Probe ready />
      </MemoryRouter>,
    );
    expect(scrollTo).toHaveBeenCalledWith(0, 840);
  });

  it.each(['/other?page=2', '/list?page=3'])('does not restore another view scroll at %s', (url) => {
    const scrollTo = vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
    sessionStorage.setItem('m8flow_list_state:y:/list?page=2', '840');
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      cb(0);
      return 0;
    });

    mount(url, { ready: true });
    expect(scrollTo).not.toHaveBeenCalled();
  });

  it('restores each query view once in a reused component', () => {
    const scrollTo = vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      cb(0);
      return 0;
    });
    sessionStorage.setItem('m8flow_list_state:y:/list?page=2', '840');
    sessionStorage.setItem('m8flow_list_state:y:/list?page=3', '240');
    const view = mount('/list?page=2', { ready: true });
    expect(scrollTo).toHaveBeenLastCalledWith(0, 840);

    act(() => api.setPage(3));
    expect(scrollTo).toHaveBeenLastCalledWith(0, 240);
    view.rerender(<MemoryRouter><Probe ready={false} /></MemoryRouter>);
    view.rerender(<MemoryRouter><Probe ready /></MemoryRouter>);
    expect(scrollTo).toHaveBeenCalledTimes(2);
  });

  it('waits for the current query to be ready and cancels a queued restore on query change', () => {
    const scrollTo = vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
    const frames = new Map<number, FrameRequestCallback>();
    let frameId = 0;
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      frames.set(++frameId, cb);
      return frameId;
    });
    const cancel = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation((id) => { frames.delete(id); });
    sessionStorage.setItem('m8flow_list_state:y:/list?page=2', '840');
    sessionStorage.setItem('m8flow_list_state:y:/list?page=3', '240');
    sessionStorage.setItem('m8flow_list_state:y:/list?page=4', '140');
    const view = mount('/list?page=2');

    act(() => api.setPage(3));
    expect(frames.size).toBe(0);
    view.rerender(<MemoryRouter><Probe ready /></MemoryRouter>);
    act(() => api.setPage(4));
    expect(cancel).toHaveBeenCalledWith(1);

    act(() => { for (const cb of frames.values()) cb(0); });
    expect(scrollTo).toHaveBeenCalledExactlyOnceWith(0, 140);
  });
});

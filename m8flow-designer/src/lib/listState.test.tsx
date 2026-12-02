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
});

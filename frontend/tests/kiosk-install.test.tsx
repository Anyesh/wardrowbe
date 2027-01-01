import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { KioskInstall } from '@/components/kiosk/kiosk-install';

const IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)';
const MAC = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)';

let media: string[] = [];
const device = (userAgent: string, touchPoints: number) => {
  vi.stubGlobal('navigator', { userAgent, maxTouchPoints: touchPoints });
};
const offerInstall = () => {
  const event = Object.assign(new Event('beforeinstallprompt', { cancelable: true }), {
    prompt: vi.fn().mockResolvedValue({}),
  });
  act(() => {
    window.dispatchEvent(event);
  });
  return event;
};

describe('KioskInstall', () => {
  beforeEach(() => {
    media = [];
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: media.includes(query) }));
    localStorage.clear();
  });
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ['an iPhone', IPHONE, 5],
    ['an iPad, which says it is a Mac', MAC, 5],
  ])('shows the way on %s until it is put away', (_, userAgent, touchPoints) => {
    device(userAgent, touchPoints);
    const { unmount } = render(<KioskInstall />);
    expect(screen.getByText('add')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'later' }));
    expect(screen.queryByText('add')).toBeNull();
    unmount();
    render(<KioskInstall />);
    expect(screen.queryByText('add')).toBeNull();
  });

  it('stays away on a Mac and once opened from the home screen', () => {
    device(MAC, 0);
    render(<KioskInstall />);
    offerInstall();
    expect(screen.queryByText('title')).toBeNull();
    device(IPHONE, 5);
    media = ['(display-mode: standalone)'];
    render(<KioskInstall />);
    expect(screen.queryByText('title')).toBeNull();
  });

  it('uses a prompt offered before it was on the page', () => {
    device('Mozilla/5.0 (Linux; Android 15)', 5);
    media = ['(pointer: coarse)'];
    const event = offerInstall();
    expect(event.defaultPrevented).toBe(true);
    render(<KioskInstall />);
    fireEvent.click(screen.getByRole('button', { name: 'install' }));
    expect(event.prompt).toHaveBeenCalledOnce();
  });

  it('installs with the prompt of the browser where there is one', () => {
    device('Mozilla/5.0 (Linux; Android 15)', 5);
    media = ['(pointer: coarse)'];
    render(<KioskInstall />);
    expect(screen.queryByText('title')).toBeNull();
    const event = offerInstall();
    fireEvent.click(screen.getByRole('button', { name: 'install' }));
    expect(event.prompt).toHaveBeenCalledOnce();
    expect(screen.queryByText('title')).toBeNull();
  });
});

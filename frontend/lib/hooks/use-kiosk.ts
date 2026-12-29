'use client';

import { useEffect, useMemo, useRef } from 'react';

import { useInfiniteOutfits } from '@/lib/hooks/use-outfits';
import { kioskOutfits } from '@/lib/outfits/kiosk-search';
import { MAX_PAGE_SIZE } from '@/lib/pagination';

// Often enough that new outfits show up and signed photo links never expire on a screen left on.
const REFRESH_INTERVAL = 5 * 60 * 1000;

/** Every outfit, page after page, so that the kiosk can search it without a request. */
export function useKioskOutfits() {
  const query = useInfiniteOutfits({}, MAX_PAGE_SIZE);
  const { data, hasNextPage, isFetching, isFetchNextPageError, fetchNextPage, refetch } = query;

  useEffect(() => {
    if (hasNextPage && !isFetching && !isFetchNextPageError) fetchNextPage();
  }, [hasNextPage, isFetching, isFetchNextPageError, fetchNextPage]);

  useEffect(() => {
    const timer = setInterval(() => refetch(), REFRESH_INTERVAL);
    return () => clearInterval(timer);
  }, [refetch]);

  const history = useMemo(() => {
    // An outfit saved between two page requests moves the others down and can repeat one.
    const byId = new Map(
      (data?.pages ?? []).flatMap((page) => page.outfits).map((outfit) => [outfit.id, outfit])
    );
    return Array.from(byId.values());
  }, [data]);
  const outfits = useMemo(() => kioskOutfits(history), [history]);

  return {
    outfits,
    /** The same with every worn copy. */
    history,
    isLoading: query.isPending,
    isError: query.isError && !data,
    retry: refetch,
    /** A later page failed, so some outfits are missing until it loads. */
    isIncomplete: isFetchNextPageError,
    retryRest: fetchNextPage,
  };
}

const ACTIVITY_EVENTS = ['pointerdown', 'touchmove', 'keydown', 'scroll'] as const;

/** Calls onIdle once each time nobody has touched the screen for the given time. */
export function useIdle(onIdle: () => void, timeout: number) {
  const latest = useRef(onIdle);
  useEffect(() => {
    latest.current = onIdle;
  }, [onIdle]);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    const restart = () => {
      clearTimeout(timer);
      timer = setTimeout(() => latest.current(), timeout);
    };
    restart();
    // Scroll does not bubble, so everything is heard on the way down.
    const options = { capture: true, passive: true };
    ACTIVITY_EVENTS.forEach((event) => window.addEventListener(event, restart, options));
    return () => {
      clearTimeout(timer);
      ACTIVITY_EVENTS.forEach((event) => window.removeEventListener(event, restart, options));
    };
  }, [timeout]);
}

/** Keeps the screen on while the page is shown, where the browser allows it (HTTPS only). */
export function useWakeLock() {
  useEffect(() => {
    if (!('wakeLock' in navigator)) return;
    let lock: WakeLockSentinel | null = null;
    let stopped = false;

    const acquire = async () => {
      if (stopped || document.visibilityState !== 'visible') return;
      try {
        const next = await navigator.wakeLock.request('screen');
        if (stopped) await next.release();
        else lock = next;
      } catch {
        // Refused, for example in low power mode: the screen just follows the device settings.
      }
    };

    acquire();
    // The browser drops the lock whenever the page is hidden.
    document.addEventListener('visibilitychange', acquire);
    return () => {
      stopped = true;
      document.removeEventListener('visibilitychange', acquire);
      lock?.release().catch(() => {});
    };
  }, []);
}

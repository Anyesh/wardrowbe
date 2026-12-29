'use client';

import { useEffect, useState, useSyncExternalStore } from 'react';
import { Share } from 'lucide-react';
import { useTranslations } from 'next-intl';

import { Button } from '@/components/ui/button';
import {
  clearInstallPrompt,
  getInstallPrompt,
  subscribeInstallPrompt,
} from '@/lib/install-prompt';

const DISMISSED_KEY = 'kiosk-install-dismissed';

function isApplePhoneOrTablet(): boolean {
  // An iPad says it is a Mac, but no Mac has a touch screen.
  return (
    /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1)
  );
}

function isOnHomeScreen(): boolean {
  return (
    window.matchMedia('(display-mode: standalone)').matches ||
    (navigator as Navigator & { standalone?: boolean }).standalone === true
  );
}

function wasDismissed(): boolean {
  try {
    return localStorage.getItem(DISMISSED_KEY) !== null;
  } catch {
    // Storage switched off: the invitation comes back on every visit.
    return false;
  }
}

/**
 * Invites a phone or tablet to keep the kiosk on its home screen. Apple lets no page do that by
 * itself, so there it can only show the way; elsewhere the browser's own prompt does it.
 */
export function KioskInstall() {
  const t = useTranslations('kiosk.install');
  // Known only in the browser, so nothing shows until it has been checked there.
  const [wanted, setWanted] = useState(false);
  const [showSteps, setShowSteps] = useState(false);
  const installPrompt = useSyncExternalStore(subscribeInstallPrompt, getInstallPrompt, () => null);

  useEffect(() => {
    if (isOnHomeScreen() || wasDismissed()) return;
    setWanted(true);
    setShowSteps(isApplePhoneOrTablet());
  }, []);

  if (!wanted || (!showSteps && !installPrompt)) return null;

  const dismiss = () => {
    setWanted(false);
    try {
      localStorage.setItem(DISMISSED_KEY, '1');
    } catch {
      // See wasDismissed.
    }
  };

  return (
    <aside
      aria-label={t('title')}
      className="fixed inset-x-4 bottom-4 z-40 mx-auto max-w-md rounded-lg border bg-card p-4 text-card-foreground shadow-lg"
    >
      <h2 className="font-semibold">{t('title')}</h2>
      <p className="text-sm text-muted-foreground">{t('body')}</p>
      {showSteps && (
        <ol className="mt-3 list-decimal space-y-1 pl-5 text-sm">
          <li>
            {t.rich('share', {
              icon: () => <Share className="inline h-4 w-4 align-text-bottom" aria-hidden="true" />,
            })}
          </li>
          <li>{t('add')}</li>
        </ol>
      )}
      <div className="mt-3 flex justify-end gap-2">
        <Button variant={showSteps ? 'outline' : 'ghost'} className="h-11" onClick={dismiss}>
          {t('later')}
        </Button>
        {installPrompt && (
          <Button
            className="h-11"
            onClick={() => {
              installPrompt.prompt().catch(() => {});
              clearInstallPrompt();
            }}
          >
            {t('install')}
          </Button>
        )}
      </div>
    </aside>
  );
}

'use client';

import { useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { Loader2 } from 'lucide-react';
import { useTranslations } from 'next-intl';

import { useAuth } from '@/lib/hooks/use-auth';
// Listens for the install prompt while the user is being signed in.
import '@/lib/install-prompt';

const LOGIN_URL = `/login?callbackUrl=${encodeURIComponent('/kiosk')}`;

/** Lets only a signed-in user through, and brings them back to the kiosk after signing in. */
export function KioskGate({ children }: { children: React.ReactNode }) {
  const t = useTranslations('kiosk');
  const router = useRouter();
  const { user, isAuthenticated, isLoading } = useAuth();
  const needsOnboarding = user?.onboarding_completed === false;

  useEffect(() => {
    if (isLoading) return;
    if (!isAuthenticated) router.replace(LOGIN_URL);
    else if (needsOnboarding) router.replace('/onboarding');
  }, [isLoading, isAuthenticated, needsOnboarding, router]);

  if (isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center" role="status">
        <Loader2 className="h-10 w-10 animate-spin text-primary" aria-hidden="true" />
        <span className="sr-only">{t('loading')}</span>
      </div>
    );
  }
  if (!isAuthenticated || needsOnboarding) return null;
  return <>{children}</>;
}

'use client';

import { useEffect } from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { useRouteEnabled } from '@/lib/hooks/use-route-enabled';

export function RouteGuard({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const routeEnabled = useRouteEnabled()(pathname);

  useEffect(() => {
    if (routeEnabled === false) router.replace('/dashboard');
  }, [routeEnabled, router]);

  if (!routeEnabled) return null;
  return <>{children}</>;
}

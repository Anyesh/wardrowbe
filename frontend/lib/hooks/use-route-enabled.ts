'use client';

import { isAiRoute } from '@/lib/ai-routes';
import { useAiUiEnabled, useUserNotificationChannelsEnabled } from '@/lib/hooks/use-features';

const NOTIFICATIONS_ROUTE = '/dashboard/notifications';

// The returned function answers undefined while the server's switches are still loading.
export function useRouteEnabled(): (pathname: string) => boolean | undefined {
  const aiUiEnabled = useAiUiEnabled();
  const userChannelsEnabled = useUserNotificationChannelsEnabled();

  return (pathname) => {
    if (isAiRoute(pathname)) return aiUiEnabled;
    if (pathname === NOTIFICATIONS_ROUTE || pathname.startsWith(NOTIFICATIONS_ROUTE + '/')) {
      return userChannelsEnabled;
    }
    return true;
  };
}

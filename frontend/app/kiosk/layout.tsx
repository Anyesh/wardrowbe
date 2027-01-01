import type { Metadata } from 'next';

import { KioskGate } from '@/components/kiosk/kiosk-gate';

// Opened from the home screen, the kiosk comes up at once and without the browser's bars.
export const metadata: Metadata = {
  manifest: '/kiosk.webmanifest',
  appleWebApp: { capable: true, title: 'Wardrowbe', statusBarStyle: 'default' },
};

export default function KioskLayout({ children }: { children: React.ReactNode }) {
  return <KioskGate>{children}</KioskGate>;
}

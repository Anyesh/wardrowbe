import type { Metadata } from 'next';

import { KioskGate } from '@/components/kiosk/kiosk-gate';

// Opened from the iPad's home screen, the page fills the screen without Safari's bars.
export const metadata: Metadata = {
  appleWebApp: { capable: true, title: 'Wardrowbe', statusBarStyle: 'default' },
};

export default function KioskLayout({ children }: { children: React.ReactNode }) {
  return <KioskGate>{children}</KioskGate>;
}

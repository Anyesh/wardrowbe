import type { ReactNode } from 'react'

// Radix opens its menu on pointer events that jsdom does not have, so the items are always shown.
export const DropdownMenu = ({ children }: { children: ReactNode }) => <>{children}</>
export const DropdownMenuTrigger = DropdownMenu
export const DropdownMenuContent = DropdownMenu
export const DropdownMenuItem = ({
  children,
  onClick,
}: {
  children: ReactNode
  onClick?: () => void
}) => (
  <button type="button" role="menuitem" onClick={onClick}>
    {children}
  </button>
)

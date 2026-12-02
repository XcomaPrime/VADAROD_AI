import type { ReactNode } from 'react';
import { useLayoutSettings } from '../hooks/useLayoutSettings';
import { LayoutContext } from './LayoutState';

export const LayoutProvider = ({ children }: { children: ReactNode }) => {
  const settings = useLayoutSettings()

  return (
    <LayoutContext.Provider value={settings}>
      {children}
    </LayoutContext.Provider>
  )
}

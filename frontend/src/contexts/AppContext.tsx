import type { ReactNode } from 'react';
import { useAppSettings } from '../hooks/useAppSettings';
import { AppContext } from './AppState';

export const AppProvider = ({ children }: { children: ReactNode }) => {
  const settings = useAppSettings()

  return (
    <AppContext.Provider value={settings}>
      {children}
    </AppContext.Provider>
  )
}

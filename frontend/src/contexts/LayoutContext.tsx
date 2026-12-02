import { useLayoutSettings } from '@/hooks/useLayoutSettings';
import { createContext, ReactNode, useContext } from 'react';

type LayoutContextType = ReturnType<typeof useLayoutSettings>

const LayoutContext = createContext<LayoutContextType | undefined>(undefined)

export const LayoutProvider = ({ children }: { children: ReactNode }) => {
  const settings = useLayoutSettings()

  return (
    <LayoutContext.Provider value={settings}>
      {children}
    </LayoutContext.Provider>
  )
}

export const useLayout = () => {
  const context = useContext(LayoutContext)
  if (context === undefined) {
    throw new Error('useLayout must be used within an LayoutProvider')
  }
  return context
}
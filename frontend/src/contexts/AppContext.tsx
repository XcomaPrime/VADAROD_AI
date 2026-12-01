import { createContext, ReactNode, useContext } from 'react'
import { useAppSettings } from '../hooks/useAppSettings'

interface AppContextType {
  language: string
  setLanguage: (lang: string) => void
  theme: string
  toggleTheme: (theme: string) => void
}

const AppContext = createContext<AppContextType | undefined>(undefined)

export const AppProvider = ({ children }: { children: ReactNode }) => {
  const settings = useAppSettings()

  return (
    <AppContext.Provider value={settings}>
      {children}
    </AppContext.Provider>
  )
}

export const useApp = () => {
  const context = useContext(AppContext)
  if (context === undefined) {
    throw new Error('useApp must be used within an AppProvider')
  }
  return context
}
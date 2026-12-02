import { createContext } from 'react'

interface AppContextType {
  language: string
  setLanguage: (lang: string) => void
  theme: string
  toggleTheme: (theme: string) => void
}

export const AppContext = createContext<AppContextType | undefined>(undefined)

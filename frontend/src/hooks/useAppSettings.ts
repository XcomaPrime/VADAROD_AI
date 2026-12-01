import { APP_THEME, LIGHT_THEME } from '../constants/constants'
import { getTheme } from '../services/getTheme'
import { useEffect, useState } from 'react'
import { useLocalStorage } from './useLocalStorage'
// import { getTheme } from '@/services/getTheme'

export const useAppSettings = () => {
  const [language, setLanguage] = useLocalStorage('language', 'ru')
  const [theme, setTheme] = useLocalStorage<string>(APP_THEME, LIGHT_THEME)
  const [isLoaded, setIsLoaded] = useState(false)

  useEffect(() => {    
    setIsLoaded(true)
  }, [])

  const toggleTheme = (theme: string) => {
    // ---- if toggler
    // let newTheme = getTheme(theme) === LIGHT_THEME ? DARK_THEME : LIGHT_THEME;
    // setTheme(newTheme)

    setTheme(getTheme(theme));
  }

  return {
    language,
    setLanguage,
    theme,
    setTheme,
    toggleTheme,
    isLoaded
  }
}
import { getThemeConfig } from '@/config/theme'
import { useApp } from '../contexts/AppContext'

export const useTheme = () => {
  const { theme: currentTheme } = useApp()
  
  // const themeConfig = {
  //   token: {
  //     colorPrimary: '#1890ff',
  //     colorBgBase: currentTheme === 'dark' ? '#141414' : '#ffffff',
  //     colorTextBase: currentTheme === 'dark' ? '#ffffff' : '#000000',
  //   },
  // }

  const themeConfig = getThemeConfig(currentTheme === 'dark')

  return {
    theme: currentTheme,
    themeConfig
  }
}
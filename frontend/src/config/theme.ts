import { theme as antdTheme } from 'antd'

export const theme = {
  colors: {
    primary: '#1890ff',
    background: {
      light: '#ffffff',
      dark: '#141414'
    },
    text: {
      light: '#000000',
      dark: '#ffffff'
    },
    border: {
      light: '#d9d9d9',
      dark: '#434343'
    }
  },
  breakpoints: {
    xs: '480px',
    sm: '576px',
    md: '768px',
    lg: '992px',
    xl: '1200px',
    xxl: '1600px'
  },
  spacing: {
    xs: '8px',
    sm: '16px',
    md: '24px',
    lg: '32px',
    xl: '48px'
  },
  defaultAlgorithm: antdTheme.defaultAlgorithm,
  darkAlgorithm: antdTheme.darkAlgorithm
}

export const getThemeConfig = (isDark: boolean) => ({
  token: {
    colorPrimary: theme.colors.primary,
    colorBgBase: isDark ? theme.colors.background.dark : theme.colors.background.light,
    colorTextBase: isDark ? theme.colors.text.dark : theme.colors.text.light,
  },
  algorithm: isDark ? undefined : undefined, // Используем нативные алгоритмы
})
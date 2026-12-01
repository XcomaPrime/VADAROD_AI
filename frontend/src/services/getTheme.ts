import { DARK_THEME, LIGHT_THEME, NATIVE_THEME } from "../constants/constants";

export const getTheme = (theme: string): string => {
  if (theme === NATIVE_THEME) {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? DARK_THEME : LIGHT_THEME
  } else return theme;
}
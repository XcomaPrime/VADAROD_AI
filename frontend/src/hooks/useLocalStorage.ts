import { APP_THEME } from '../constants/constants';
import { getTheme } from '../services/getTheme';
import { useState } from 'react';

export const useLocalStorage = <T>(key: string, initialValue: T) => {
  const [storedValue, setStoredValue] = useState<T | string>(() => {
    try {
      let item = window.localStorage.getItem(key);
      if (item) item = JSON.parse(item);
      if (key === APP_THEME) {
        if (item) item = getTheme(item);
      }      
      return item ? item : initialValue
    } catch (error) {
      return initialValue
    }
  })

  const setValue = (value: T | ((val: T | string) => T)) => {
    try {
      const valueToStore = value instanceof Function ? value(storedValue) : value
      setStoredValue(valueToStore)
      window.localStorage.setItem(key, JSON.stringify(valueToStore))
    } catch (error) {
      console.error(`Error setting localStorage key "${key}":`, error)
    }
  }

  return [storedValue, setValue] as const
}
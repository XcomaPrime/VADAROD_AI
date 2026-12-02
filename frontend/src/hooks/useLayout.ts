import { useContext } from 'react';
import { LayoutContext } from '../contexts/LayoutState';

export const useLayout = () => {
  const context = useContext(LayoutContext)
  if (context === undefined) {
    throw new Error('useLayout must be used within an LayoutProvider')
  }
  return context
}

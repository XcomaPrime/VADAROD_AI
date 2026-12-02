import type { useLayoutSettings } from '@/hooks/useLayoutSettings';
import { createContext } from 'react';

type LayoutContextType = ReturnType<typeof useLayoutSettings>

export const LayoutContext = createContext<LayoutContextType | undefined>(undefined)

import { useEffect, useState } from 'react';
import type { Forecast } from './ForecastTable';

export interface ChatMessage {
  type: 'user' | 'agent';
  text: string;
  json?: Record<string, unknown> | null;
  paymentPreview?: string;
  forecast?: Forecast;
  choices?: string[];
}

interface SavedChat {
  id: string;
  messages: ChatMessage[];
  activePreview: string | null;
  retryPreview: string | null;
  updated: number;
}
const prefix = 'sbergid.dialog.v1.';
const currentKey = 'sbergid.current-dialog';

function emptyChat(id: string = crypto.randomUUID()): SavedChat {
  return { id, messages: [], activePreview: null, retryPreview: null, updated: 0 };
}

function readHistory(): SavedChat[] {
  try {
    const chats: SavedChat[] = [];
    for (const key of Object.keys(localStorage)) {
      if (!key.startsWith(prefix)) continue;
      try {
        const chat = JSON.parse(localStorage.getItem(key) || 'null');
        if (chat?.id && key === prefix + chat.id && Array.isArray(chat.messages) &&
            chat.messages.length && chat.messages.every((m: ChatMessage) =>
              m && ['user','agent'].includes(m.type) && typeof m.text === 'string')) chats.push(chat);
      } catch { /* Skip a damaged entry. */ }
    }
    return chats.sort((a,b) => b.updated - a.updated);
  } catch { return []; }
}

export function useChatHistory() {
  const [chats, setChats] = useState(readHistory);
  const [initial] = useState(() => {
    try {
      const current = sessionStorage.getItem(currentKey) ?? sessionStorage.getItem("vadarod-bank-session");
      const id = current && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(current) ? current : undefined;
      return chats.find(chat => chat.id === id) ?? emptyChat(id);
    }
    catch { return emptyChat(); }
  });
  const [id, setId] = useState(initial.id);
  const [dialog, setDialog] = useState(initial.messages);
  const [activePreview, setActivePreview] = useState(initial.activePreview);
  const [retryPreview, setRetryPreview] = useState(initial.retryPreview);
  const [storageError, setStorageError] = useState(false);

  useEffect(() => {
    try { sessionStorage.setItem(currentKey, id); } catch { /* In-memory mode. */ }
  }, [id]);

  useEffect(() => {
    if (!dialog.length) return;
    const chat = {id, messages: dialog.filter(m => m.text || m.json || m.paymentPreview), activePreview, retryPreview, updated: Date.now()};
    if (!chat.messages.length) return;
    const persist = () => {
      try { localStorage.setItem(prefix + id, JSON.stringify(chat)); setStorageError(false); }
      catch { setStorageError(true); }
      setChats(list => [chat, ...list.filter(c => c.id !== id)]);
    };
    const timer = window.setTimeout(persist, 120);
    window.addEventListener('pagehide', persist);
    return () => { window.clearTimeout(timer); window.removeEventListener('pagehide', persist); };
  }, [id, dialog, activePreview, retryPreview]);

  useEffect(() => {
    const sync = (e: StorageEvent) => { if (e.key?.startsWith(prefix)) setChats(readHistory()); };
    window.addEventListener('storage', sync);
    return () => window.removeEventListener('storage', sync);
  }, []);

  function open(chat = emptyChat()) {
    if (chat.id === id) return;
    // Flush the current turn even when switching before the debounced write.
    if (dialog.length) {
      const current = {id, messages: dialog.filter(m => m.text || m.json || m.paymentPreview), activePreview, retryPreview, updated: Date.now()};
      try { localStorage.setItem(prefix + id, JSON.stringify(current)); } catch { setStorageError(true); }
      setChats(list => [current, ...list.filter(c => c.id !== id)]);
    }
    setId(chat.id); setDialog(chat.messages); setActivePreview(chat.activePreview); setRetryPreview(chat.retryPreview);
  }
  return {chats, sessionId:id, dialog, setDialog, activePreview, setActivePreview, retryPreview, setRetryPreview, open, storageError};
}

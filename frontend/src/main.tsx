import { startTransition, StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import "./styles/normalize.css"
import App from './App'

const rootElement = document.getElementById('root');

if (rootElement) {
  const root = createRoot(rootElement);
  // Рендерим в startTransition, чтобы снизить TBT
  startTransition(() => {
    root.render(<>
      <StrictMode>
        <App />
      </StrictMode>
      </>
    );
  });
  
} else {
  console.error('Элемент #root не найден!');
}
// import './App.css'
import ChatStream from './ChatStream'
import { AppProvider } from './contexts/AppContext'
import './index.css'
// import { Router } from './router'
import './styles/root.css'

const App = () => {
  return (
    <AppProvider>
      <ChatStream />
    </AppProvider>
  )
}

export default App;

// // В JS
// document.documentElement.setAttribute('data-theme', 'dark'); // для тёмной
// document.documentElement.setAttribute('data-theme', 'light'); // для светлой

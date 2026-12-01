import { createBrowserRouter, RouterProvider } from 'react-router-dom'
import { lazy, Suspense, useEffect } from 'react'

// const LoginPage = lazy(() => import('./pages/login/LoginPage'))
const DashboardPage = lazy(() => import('./pages/dashboard/DashboardPage'))
const Layout = lazy(() => import('./components/layout/Layout'))

const router = createBrowserRouter([
  // {
  //   path: '/login',
  //   Component: LoginPage
  // },
  {
    path: '/',
    Component: Layout,
    children: [
      {
        index: true,
        Component: DashboardPage
      },
      {
        path: 'dashboard',
        Component: DashboardPage
      }
    ]
  }
])

export const Router = () => {
  // Предзагружаем критические маршруты после начальной загрузки
  useEffect(() => {
    const preloadCriticalRoutes = async () => {
      if (window.location.pathname === '/login') {
        await import('./pages/login/LoginPage')
      } else {
        await Promise.all([
          import('./pages/dashboard/DashboardPage'),
          import('./components/layout/Layout')
        ])
      }
    }

    // Запускаем предзагрузку после того как основной поток освободится
    // setTimeout(preloadCriticalRoutes, 100)
    preloadCriticalRoutes()
  }, [])

  return (
    <Suspense fallback={<div>Loading...</div>}>
      <RouterProvider router={router} />
    </Suspense>
  )
}
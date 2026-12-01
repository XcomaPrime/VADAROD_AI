import { defineConfig  } from 'vite';
import react from '@vitejs/plugin-react-swc';
import vitePluginImp from 'vite-plugin-imp';
import { VitePWA } from 'vite-plugin-pwa';
import viteCompression, { defineAlgorithm } from 'vite-plugin-compression2';
import { constants as ZlibConstants } from "zlib"
import path from 'path';

// https://vite.dev/config/
export default defineConfig(({ command, mode }) => {
  const isDev = command === 'serve' || mode === 'development';
  const isProd = !isDev;

  return {
    root: '.',
    server: {
      proxy: {
        '/api': {
          target: 'http://127.0.0.1:8000',
          changeOrigin: true,
        },
      },
      headers: {
        'Content-Security-Policy': "connect-src 'self' http://127.0.0.1:8000",
      }
    },
    plugins: [
      react(),
      vitePluginImp({
        libList: [
          {
            libName: 'antd',
            style: (name) => `antd/es/${name}/style/index.js`,
          },
        ],
      }),
      isProd && viteCompression({
        algorithms: [
          defineAlgorithm("brotliCompress", {          
            params: {
              [ZlibConstants.BROTLI_PARAM_QUALITY]: 11,
            },
          }),
          defineAlgorithm("gzip", {
            level: 9,
          }),
        ],
        threshold: 1024,
        deleteOriginalAssets: false,
      })      
    ],
    resolve: {
      alias: {
        '@': path.resolve(__dirname, './src')
      }
    },
    build: {
      target: 'es2022',
      sourcemap: isDev,
      drop: isDev ? [] : ['console', 'debugger'],
      minify: 'esbuild', // isDev ? 'esbuild' : 'terser',
      supported: {
        'top-level-await': true,
        'dynamic-import': true
      },
      outDir: 'dist',
      emptyOutDir: true,
      terserOptions: {
        format: {
          comments: false
        },
        compress: {
          passes: 2,
          drop_console: !isDev,
          drop_debugger: true,
          pure_funcs: isDev ? [] : ['console.log', 'console.debug']
        },
        keep_classnames: true, // Сохраняем имена классов для дебага
        keep_fnames: true // Сохраняем имена функций
      },
      chunkSizeWarningLimit: 1000,
      cssCodeSplit: true,
      cssMinify: isDev ? 'esbuild' : 'lightningcss',
      reportCompressedSize: true,
      commonjsOptions: {
        transformMixedEsModules: true, // критично для dayjs, classnames и react-is
        include: [/node_modules/],
      },
      rollupOptions: {
        preserveEntrySignatures: 'strict',
        input: './index.html',
        output: {

          manualChunks(id) { 
            if (!id) return;          
            // React и ReactDOM в отдельный чанк
            // if (id.includes('node_modules/react/') || id.includes('node_modules/react-dom/')) {
            //   return 'vendor-react';
            // }

            if (id.includes('node_modules/react-router-dom')) return 'vendor-router';
            
            // // Ant Design - ОЧЕНЬ тяжелый, выносим отдельно
            // if (id.includes('node_modules/antd/') || id.includes('node_modules/@ant-design/')) {
            //   return 'vendor-antd';
            // }
            
            // Charts и тяжелые библиотеки
            if (id.includes('node_modules/apexcharts') || id.includes('node_modules/react-apexcharts')) {
              return 'vendor-charts';
            }
            
            // PDF
            if (id.includes('node_modules/pdfjs-dist')) {
              return 'vendor-pdf';
            }

            if (id.includes('node_modules/@tanstack')) return 'vendor-query';

            if (id.includes('i18next') || id.includes('i18next-browser-languagedetector')) return 'vendor-i18n';

            if (id.includes('react-router')) return 'vendor-router';

            // Анти-шаблон: выносим НЕиспользуемые компоненты в отдельные чанки
            if (id.includes('rc-tree')) return 'vendor-unused-tree';
            if (id.includes('react-slick')) return 'vendor-unused-slick';
            if (id.includes('antd/es/tabs')) return 'vendor-unused-tabs';
            if (id.includes('rc-table')) return 'vendor-unused-table';
            if (id.includes('antd/es/collapse')) return 'vendor-unused-collapse';
          
            // Остальные vendor модули
            if (id.includes('node_modules')) {
              return 'vendor-other';
            }
          },
          
          assetFileNames: (assetInfo) => {
            const assetName = assetInfo.names?.[0] ?? '';
            if (assetName.endsWith('.woff2')) return 'fonts/[name].[hash][extname]';
            return 'assets/[name].[hash][extname]';
          },
          entryFileNames: 'assets/[name].[hash].js',
          chunkFileNames: 'assets/[name].[hash].js',
          inlineDynamicImports: false
        }
      },
    },
    css: {
      transformer: 'lightningcss',
      lightningcss: {
        cssModules: false,
        drafts: {
          nesting: true,
          customMedia: true
        },
        sourceMap: isDev,
        minify: !isDev,
        targets: { chrome: 90, firefox: 90, safari: 14 }
      }
    },
    esbuild: {
      sourcemap: isDev,
      // drop: ['console', 'debugger'],
      target: 'es2022',
      jsx: 'automatic'
    },
    optimizeDeps: {
      include: [
        'react', 
        'react-dom', 
        'react-router-dom', 
        'react-dom/client', 
        'react/jsx-runtime',
        'react-is',
        'classnames',
        'json2mq',
        'copy-to-clipboard',
        'dayjs',
        'dayjs/plugin/advancedFormat',
        'dayjs/plugin/customParseFormat',
        'dayjs/plugin/localeData',
        'dayjs/plugin/weekOfYear',
        'dayjs/plugin/weekYear',
        'dayjs/plugin/weekday'
      ],
      exclude: ['apexcharts', 'pdfjs-dist', 'antd'],
      esbuildOptions: {
        target: 'es2022',
        supported: {
          'top-level-await': true
        }
      }
    }
  };
});

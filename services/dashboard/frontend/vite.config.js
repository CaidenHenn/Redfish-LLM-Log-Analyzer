import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';

const dashboardApiUrl = process.env.DASHBOARD_API_URL || 'http://127.0.0.1:8080';

export default defineConfig({
  plugins: [react()],
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
  server: {
    host: '0.0.0.0',
    port: 5173,
    watch: {
      usePolling: true,
      interval: 200,
    },
    proxy: {
      '/api': dashboardApiUrl,
      '/health': dashboardApiUrl,
    },
  },
});

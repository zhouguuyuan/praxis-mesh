import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

const apiTarget = process.env.PRAXISMESH_API_TARGET ?? 'http://127.0.0.1:8765';
if (!['127.0.0.1', 'localhost', '[::1]'].includes(new URL(apiTarget).hostname)) {
  throw new Error('The development proxy allows only the local API and cannot forward project data to external services');
}

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    strictPort: true,
    proxy: {
      '/api': { target: apiTarget, ws: true },
    },
  },
  build: { sourcemap: false },
});

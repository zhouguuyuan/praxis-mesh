import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

const apiTarget = process.env.PRAXISMESH_API_TARGET ?? 'http://127.0.0.1:8765';
if (!['127.0.0.1', 'localhost', '[::1]'].includes(new URL(apiTarget).hostname)) {
  throw new Error('开发代理仅允许本机 API，不能把项目数据转发到外部服务');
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

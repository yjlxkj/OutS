import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  // 产物输出到 frontend/dist，由后端 FastAPI 静态挂载
  build: {
    outDir: '../dist',
    emptyOutDir: true,
    chunkSizeWarningLimit: 1500,
  },
  server: {
    // 开发时走后端真实接口，避免跨域
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8001',
      '/images': 'http://127.0.0.1:8001',
    },
  },
})
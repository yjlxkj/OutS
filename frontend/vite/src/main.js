// Vite 入口：Vue 应用从 main.js 启动，挂载到 index.html 的 #app
import { createApp } from 'vue'
import App from './App.vue'
import './style.css'   // 全局样式（迁移自原 style.css）

createApp(App).mount('#app')
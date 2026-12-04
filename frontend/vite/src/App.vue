<script setup>
// 组合式 API：<script setup> 里可以直接写逻辑，ref/reactive 创建响应式状态
import { ref, onMounted } from 'vue'
import { useChat } from './composables/useChat'
import SessionSidebar from './components/SessionSidebar.vue'
import MessageArea from './components/MessageArea.vue'
import Composer from './components/Composer.vue'

const { messages, streaming, sessionId, send, stop } = useChat()

// 侧栏的开关状态（导航相关
const sidebarOpen = ref(false)

// 会话列表（从接口拉取）
const sessions = ref([])

async function loadSessions() {
  const res = await fetch('/api/sessions')
  const data = await res.json()
  sessions.value = data.sessions || []
}
onMounted(loadSessions)

// 新建对话：清空消息、清空会话 id
function newSession() {
  messages.value = []
  sessionId.value = null
}

// 打开历史会话：拉取它的历史消息
async function openSession(id) {
  sessionId.value = id
  const res = await fetch(`/api/sessions/${id}/messages`)
  const data = await res.json()
  // 后端 role 用 "assistant"/"user"，前端气泡用 "ai"；kind 区分 normal/analyze
  messages.value = (data.messages || []).map((m) => ({
    role: m.role === 'assistant' ? 'ai' : m.role,
    content: m.content,
    images: m.images || [],
    kind: m.kind || 'normal',
  }))
}

// 发送逻辑入口（组合式函数里已封装）
function onSend(text, opts) {
  send(text, { ...opts, sessionId: sessionId.value })
}

// 深度思考等开关状态（要不要也从 localStorage 初始）
const deepThink = ref(localStorage.getItem('outs_deep_think') === '1')
const webSearch = ref(localStorage.getItem('outs_web_search') === '1')
</script>

<template>
  <div class="app">
    <SessionSidebar
      :sessions="sessions"
      :open="sidebarOpen"
      @new="newSession"
      @open="openSession"
    />
    <main class="main">
      <header class="topbar">
        <button class="menu-btn" type="button" @click="sidebarOpen = true">☰</button>
        <span class="topbar-title">会话</span>
      </header>
      <MessageArea :messages="messages" :streaming="streaming" />
      <Composer
        :streaming="streaming"
        :deep-think="deepThink"
        :web-search="webSearch"
        @send="onSend"
        @stop="stop"
        @update:deepThink="(v) => (deepThink = v)"
        @update:webSearch="(v) => (webSearch = v)"
      />
    </main>
  </div>
</template>
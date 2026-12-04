<script setup>
// 输入区：深度思考/剖析/网络搜索开关 + 输入框 + 发送/停止按钮
import { ref } from 'vue'

const props = defineProps({
  streaming: { type: Boolean, default: false },
  deepThink: { type: Boolean, default: false },
  webSearch: { type: Boolean, default: false },
})

const emit = defineEmits(['send', 'stop', 'update:deepThink', 'update:webSearch'])

const text = ref('')
const inputEl = ref(null)

function handleSend() {
  const value = text.value.trim()
  if (!value || props.streaming) return
  emit('send', value, { deepThink: props.deepThink, webSearch: props.webSearch })
  text.value = ''
}

// Enter 发送，Shift+Enter 换行
function onKeydown(e) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    handleSend()
  }
}

function toggleDeep() {
  const v = !props.deepThink
  emit('update:deepThink', v)
  localStorage.setItem('outs_deep_think', v ? '1' : '0')
}

function toggleWeb() {
  const v = !props.webSearch
  emit('update:webSearch', v)
  localStorage.setItem('outs_web_search', v ? '1' : '0')
}
</script>

<template>
  <footer class="composer">
    <div class="composer-tools">
      <button class="think-btn" type="button" @click="toggleDeep">
        <span class="think-btn-icon">✦</span><span>深度思考</span>
      </button>
      <button class="think-btn" type="button" @click="$emit('send', '', { deepThink: props.deepThink, webSearch: props.webSearch, analyze: true })">
        <span class="think-btn-icon">◈</span><span>剖析对话</span>
      </button>
      <button class="think-btn" type="button" @click="toggleWeb">
        <span class="think-btn-icon">◎</span><span>网络搜索</span>
      </button>
    </div>

    <div class="input-wrap">
      <textarea
        ref="inputEl"
        v-model="text"
        rows="1"
        placeholder="发送消息…（Enter 发送，Shift+Enter 换行）"
        @keydown="onKeydown"
      ></textarea>

      <!-- 播放/停止切换 -->
      <button v-if="!streaming" class="send-btn" type="button" title="发送" @click="handleSend">
        <svg viewBox="0 0 24 24" width="18" height="18"><path fill="currentColor" d="M2 21l21-9L2 3v7l15 2-15 2z"/></svg>
      </button>
      <button v-else class="stop-btn" type="button" title="停止生成" @click="$emit('stop')">
        <span class="stop-dot"></span>
      </button>
    </div>
  </footer>
</template>
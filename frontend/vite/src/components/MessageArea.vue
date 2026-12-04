<script setup>
// 消息区：把 messages 列表渲染成对话气泡
import { computed } from 'vue'
import { marked } from 'marked'

const props = defineProps({
  messages: { type: Array, default: () => [] },
  streaming: { type: Boolean, default: false },
})

const hasMessages = computed(() => props.messages.length > 0)

// 用 marked 渲染 AI 的 Markdown（和原 renderMarkdown 同一套逻辑）
function renderMarkdown(text) {
  return marked.parse(text || '', { breaks: true, gfm: true })
}

// 判断是不是剖析报告气泡（kind === 'analyze' 且是 AI 角色）
function isAnalyze(m) {
  return m.role !== 'user' && m.kind === 'analyze'
}
</script>

<template>
  <section class="messages">
    <!-- v-if：没有消息时显示欢迎页 -->
    <div v-if="!hasMessages" class="welcome">
      <h1>有什么想说的？</h1>
    </div>

    <!-- v-for 渲染每条消息 -->
    <div
      v-for="(m, i) in messages"
      :key="i"
      class="msg-row"
      :class="[m.role, isAnalyze(m) ? 'analyze-row' : '']"
    >
      <div class="msg-inner">
        <div class="avatar" :class="m.role === 'user' ? 'human' : 'ai'">
          {{ m.role === 'user' ? '我' : '' }}
        </div>
        <div class="msg-col">
          <div v-if="isAnalyze(m)" class="analyze-head">
            <div class="analyze-tag">◈ 镜片剖析 · 这段对话的会诊报告</div>
          </div>
          <!-- v-html 渲染 Markdown；图片用 v-for 遍历 -->
          <div class="bubble" :class="[m.role === 'ai' ? 'md' : '', isAnalyze(m) ? 'bubble-analyze' : '']">
            <img
              v-for="(p, j) in m.images"
              :key="j"
              class="msg-img"
              :src="p"
              alt=""
              @click="window.open(p, '_blank')"
            />
            <template v-if="m.role === 'user'">
              <span>{{ m.content }}</span>
            </template>
            <template v-else>
              <div v-html="renderMarkdown(m.content)"></div>
            </template>
          </div>
        </div>
      </div>
    </div>

    <!-- 正在生成的光标提示 -->
    <div v-if="streaming" class="streaming-hint">…</div>
  </section>
</template>
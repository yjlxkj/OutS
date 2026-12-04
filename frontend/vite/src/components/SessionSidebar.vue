<script setup>
// 侧栏组件：展示会话列表 + 新建对话 + 设置入口
// defineProps 声明父组件传给本组件的属性（单向数据流）
const props = defineProps({
  sessions: { type: Array, default: () => [] },
  open: { type: Boolean, default: false },
})
</script>

<template>
  <aside class="sidebar">
    <div class="brand">
      <span class="logo"></span>
      <span class="brand-name">outsider</span>
    </div>
    <button class="new-chat" type="button" @click="$emit('new')">+ 新建对话</button>
    <nav class="session-list">
      <!-- v-for 列表渲染：key 帮助 Vue 高效复用/更新节点 -->
      <button
        v-for="s in sessions"
        :key="s.id"
        class="session-item"
        type="button"
        @click="$emit('open', s.id)"
      >
        <span class="session-title">{{ s.title || '新会话' }}</span>
      </button>
    </nav>
    <div class="sidebar-foot">
      <button class="sidebar-settings" type="button" @click="$emit('settings')">
        <span class="sidebar-settings-icon">⚙</span>
        <span>设置</span>
      </button>
    </div>
  </aside>
</template>
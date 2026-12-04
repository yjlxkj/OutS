/**
 * useChat —— 组合式函数（Composable）
 * 组合式 API 的核心思想：把某一块独立功能（这里是对话 + SSE 流式接收）
 * 封装成一个函数，返回响应式状态和方法。谁用谁调，逻辑不散落在组件里。
 */
import { ref } from 'vue'

export function useChat() {
  // ref() 创建响应式数据：值变化时，用到它的模板会自动更新
  const messages = ref([])          // 当前会话的所有消息
  const streaming = ref(false)      // 是否正在生成
  const sessionId = ref(null)       // 当前会话 id
  const abortCtrl = ref(null)       // 用于停止生成（AbortController）

  // 发送一条消息（analyze=true 表示走“剖析对话”）
  async function send(userText, { deepThink, webSearch, analyze, images, sessionId: sid } = {}) {
    if (streaming.value) return
    streaming.value = true
    if (sid !== undefined) sessionId.value = sid

    // 普通消息才 push 用户气泡；剖析会话不产生用户输入
    if (!analyze) {
      messages.value.push({ role: 'user', content: userText, images: images || [] })
    }

    const ctrl = new AbortController()
    abortCtrl.value = ctrl

    // 放一个空的 AI 气泡占位，流式往里填
    const aiMsg = { role: 'ai', content: '', kind: analyze ? 'analyze' : 'normal' }
    messages.value.push(aiMsg)

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: ctrl.signal,
        body: JSON.stringify({
          message: analyze ? '' : userText,
          session_id: sessionId.value,
          deep_think: deepThink,
          web_search: webSearch,
          analyze,
          images: images || [],
        }),
      })

      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buf = ''

      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buf += decoder.decode(value, { stream: true })

        // 按空行切分 SSE 事件；事件体最后一行完整才处理
        const lines = buf.split('\n')
        buf = lines.pop() // 保留不完整的尾部等下一块

        for (const line of lines) {
          if (!line.startsWith('data:')) continue
          const data = line.slice(5).trim()
          if (!data) continue
          const evt = safeParse(data)
          if (!evt) continue
          handleEvent(evt)
        }
      }
    } catch (e) {
      if (e.name !== 'AbortError') console.error('chat stream error', e)
    } finally {
      streaming.value = false
      abortCtrl.value = null
    }
  }

  // 处理后端下发的 SSE 事件类型
  function handleEvent(evt) {
    switch (evt.type) {
      case 'session':
        sessionId.value = evt.session_id
        break
      case 'thinking':
        // 深度思考块内容：暂存到当前 AI 气泡（可折叠展示）
        if (messages.value.length) {
          messages.value[messages.value.length - 1].thinking = evt.content
        }
        break
      case 'token':
        // 流式 token：追加到最后一个 AI 气泡
        if (messages.value.length) {
          messages.value[messages.value.length - 1].content += evt.content || evt.text || ''
        }
        break
      case 'notice':
        // 系统提示（如寒暄停手）
        if (messages.value.length) {
          messages.value[messages.value.length - 1].content += evt.content || ''
        }
        break
      case 'error':
        if (messages.value.length) {
          messages.value[messages.value.length - 1].content = evt.content || '出错了'
        }
        break
      case 'done':
        break
      default:
        break
    }
  }

  function stop() {
    if (abortCtrl.value) abortCtrl.value.abort()
  }

  function safeParse(text) {
    try { return JSON.parse(text) } catch { return null }
  }

  return { messages, streaming, sessionId, send, stop }
}
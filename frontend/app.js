/* OutD 前端：会话管理 + SSE 流式渲染 */
(() => {
  const $ = (id) => document.getElementById(id);
  const messagesEl = $("messages");
  const welcomeEl = $("welcome");
  const sessionListEl = $("sessionList");
  const inputEl = $("input");
  const sendBtn = $("sendBtn");
  const stopBtn = $("stopBtn");
  const topbarTitle = $("topbarTitle");
  const sidebar = $("sidebar");
  const appEl = $("app");
  const thinkBtn = $("thinkBtn");
  const analyzeBtn = $("analyzeBtn");
  const webBtn = $("webBtn");
  const imgBtn = $("imgBtn");
  const imgInput = $("imgInput");
  const imgBar = $("imgBar");
  const inputWrap = $("inputWrap");
  const dropHint = $("dropHint");

  // 待发送图片：{path: 服务端路径, url: 本地 dataURL（即时预览用）}
  let pendingImages = [];
  const MAX_IMAGES = 3;

  let currentSessionId = null;
  let streaming = false;
  let abortCtrl = null;
  let deepThink = localStorage.getItem("outs_deep_think") === "1";
  let webSearch = localStorage.getItem("outs_web_search") === "1";

  /* ---------------- 工具 ---------------- */

  const escapeHtml = (s) =>
    s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

  function renderMarkdown(text) {
    if (window.marked) {
      // 兜底：marked 遵循 CommonMark，中文句读标点紧贴闭合 **（如"十分钟。**"）时
      // 不构成右边界、加粗不渲染、星号会裸露——把闭合 ** 挪到标点前面
      const fixed = text.replace(/([，。！？；：、…」』）】”])\*\*(?!\*)/g, "**$1");
      return marked.parse(fixed, { breaks: true, gfm: true });
    }
    return escapeHtml(text).replace(/\n/g, "<br>");
  }

  function scrollToBottom() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  /* ---------------- 消息气泡 ---------------- */

  function addMessage(role, content = "", images = [], kind = "normal") {
    // 后端历史用 "assistant"，实时气泡用 "ai"，归一化避免行类名分叉
    if (role === "assistant") role = "ai";
    welcomeEl.style.display = "none";
    const isAnalyze = role !== "user" && kind === "analyze";
    const row = document.createElement("div");
    row.className = `msg-row ${role}${isAnalyze ? " analyze-row" : ""}`;
    row.innerHTML = `
      <div class="msg-inner">
        <div class="avatar ${role === "user" ? "human" : "ai"}">${
      role === "user" ? "我" : ""
    }</div>
        <div class="msg-col">
          ${
            isAnalyze
              ? `<div class="analyze-head">
                  <div class="analyze-tag">◈ 镜片剖析 · 这段对话的会诊报告</div>
                  <button class="analyze-export" type="button" title="把报告保存成一张长图">导出长图</button>
                </div>`
              : ""
          }
          <div class="bubble ${role === "ai" ? "md" : ""}${
      isAnalyze ? " bubble-analyze" : ""
    }"></div>
        </div>
      </div>`;
    const bubble = row.querySelector(".bubble");
    if (role === "user") {
      // 图片在上、文字在下；图片路径服务端生成，仍过 escapeHtml 防属性注入
      (images || []).forEach((p) => {
        const im = document.createElement("img");
        im.className = "msg-img";
        im.src = p;
        im.alt = "";
        im.onclick = () => window.open(p, "_blank");
        bubble.appendChild(im);
      });
      if (content) bubble.appendChild(document.createTextNode(content));
    } else {
      bubble.innerHTML = renderMarkdown(content);
    }
    messagesEl.appendChild(row);
    scrollToBottom();
    if (isAnalyze) {
      // 记住原始 markdown（导出长图用）；流式会话先禁用按钮，done 后再启用
      bubble._rawMarkdown = content;
      bubble._exportBtn = row.querySelector(".analyze-export");
      if (bubble._exportBtn) {
        bubble._exportBtn.disabled = !(content && content.trim());
        bubble._exportBtn.onclick = (e) => {
          e.stopPropagation();
          exportReportImage(bubble);
        };
      }
    }
    return bubble;
  }

  function appendStreaming(bubble, fullText, done) {
    if (done) {
      bubble.innerHTML = renderMarkdown(fullText);
    } else {
      // 流式过程中用纯文本 + 光标，保证速度和稳定
      bubble.innerHTML = escapeHtml(fullText) + '<span class="typing-cursor"></span>';
    }
    scrollToBottom();
  }

  /* ---------------- 会话列表 ---------------- */

  // 菜单图标（单色 currentColor）
  const ICON = {
    pin: '<svg viewBox="0 0 24 24" width="15" height="15"><path fill="currentColor" d="M16 9V4h1c.55 0 1-.45 1-1s-.45-1-1-1H7c-.55 0-1 .45-1 1s.45 1 1 1h1v5c0 1.66-1.34 3-3 3v2h5.97v7l1.03 1 1.03-1v-7H19v-2c-1.66 0-3-1.34-3-3z"/></svg>',
    edit: '<svg viewBox="0 0 24 24" width="15" height="15"><path fill="currentColor" d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/></svg>',
    download: '<svg viewBox="0 0 24 24" width="15" height="15"><path fill="currentColor" d="M19 9h-4V3H9v6H5l7 7 7-7zM5 18v2h14v-2H5z"/></svg>',
    trash: '<svg viewBox="0 0 24 24" width="15" height="15"><path fill="currentColor" d="M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z"/></svg>',
  };

  // 全局唯一的操作浮层（fixed 定位，避免被列表 overflow 裁剪）
  const menuEl = document.createElement("div");
  menuEl.className = "session-menu";
  document.body.appendChild(menuEl);
  let menuSession = null;

  function closeSessionMenu() {
    menuEl.classList.remove("open");
    menuSession = null;
  }

  function openSessionMenu(s, anchor) {
    menuSession = s;
    const pinned = !!s.pinned_at;
    menuEl.innerHTML = `
      <button data-action="pin" type="button">
        <span class="mi-icon">${ICON.pin}</span>${pinned ? "取消置顶" : "置顶"}
      </button>
      <button data-action="rename" type="button">
        <span class="mi-icon">${ICON.edit}</span>重命名
      </button>
      <button data-action="export" type="button">
        <span class="mi-icon">${ICON.download}</span>导出日记
      </button>
      <button data-action="delete" class="danger" type="button">
        <span class="mi-icon">${ICON.trash}</span>删除
      </button>`;

    const rect = anchor.getBoundingClientRect();
    const menuW = 168,
      menuH = 184;
    menuEl.style.left =
      Math.max(8, Math.min(rect.right - menuW + 12, window.innerWidth - menuW - 8)) + "px";
    menuEl.style.top =
      Math.max(8, Math.min(rect.bottom + 4, window.innerHeight - menuH - 8)) + "px";
    menuEl.classList.add("open");
  }

  document.addEventListener("click", (e) => {
    if (!menuEl.classList.contains("open")) return;
    if (menuEl.contains(e.target)) return;
    if (e.target.closest(".session-more")) return; // 由条目自己的处理器接管
    closeSessionMenu();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeSessionMenu();
  });
  window.addEventListener("resize", closeSessionMenu);
  menuEl.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-action]");
    if (!btn || !menuSession) return;
    const s = menuSession;
    const action = btn.dataset.action;
    closeSessionMenu();
    if (action === "pin") togglePin(s);
    else if (action === "rename") {
      const item = sessionListEl.querySelector(`[data-sid="${s.id}"]`);
      if (item) startRename(s, item);
    } else if (action === "export") exportDiary(s);
    else if (action === "delete") deleteSession(s);
  });

  async function patchSession(sid, body) {
    const res = await fetch(`/api/sessions/${sid}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
  }

  async function togglePin(s) {
    try {
      await patchSession(s.id, { pinned: !s.pinned_at });
      await loadSessions();
    } catch (err) {
      alert("操作失败：" + err.message);
    }
  }

  async function deleteSession(s) {
    if (!confirm("删除这个会话？")) return;
    try {
      const res = await fetch(`/api/sessions/${s.id}`, { method: "DELETE" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      if (s.id === currentSessionId) newSession();
      else await loadSessions();
    } catch (err) {
      alert("删除失败：" + err.message);
    }
  }

  function startRename(s, item) {
    const titleEl = item.querySelector(".title");
    if (!titleEl) return;
    const input = document.createElement("input");
    input.className = "rename-input";
    input.value = s.title || "新会话";
    input.maxLength = 30;
    titleEl.replaceWith(input);
    input.focus();
    input.select();

    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      const newTitle = save ? input.value.trim() || "新会话" : s.title || "新会话";
      if (save && newTitle !== s.title) {
        try {
          await patchSession(s.id, { title: newTitle });
          s.title = newTitle;
          if (s.id === currentSessionId) topbarTitle.textContent = newTitle;
        } catch (err) {
          alert("重命名失败：" + err.message);
        }
      }
      await loadSessions();
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        finish(true);
      } else if (e.key === "Escape") {
        e.preventDefault();
        finish(false);
      }
    });
    input.addEventListener("blur", () => finish(true));
  }

  const pad2 = (n) => String(n).padStart(2, "0");
  const fmtDate = (iso) => {
    const d = new Date(iso);
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  };
  const fmtHM = (iso) => {
    const d = new Date(iso);
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  };
  const safeFileName = (name) =>
    (name || "新会话")
      .replace(/[\\/:*?"<>|\r\n\t]/g, "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 24) || "新会话";

  // 同源图片路径 -> data URL（导出的 md 单文件可直接看图）；失败返回 null
  async function imageToDataUrl(path) {
    try {
      const res = await fetch(path);
      if (!res.ok) return null;
      const blob = await res.blob();
      return await new Promise((resolve) => {
        const fr = new FileReader();
        fr.onload = () => resolve(fr.result);
        fr.onerror = () => resolve(null);
        fr.readAsDataURL(blob);
      });
    } catch {
      return null;
    }
  }

  // 把一段对话编成日记式 Markdown：原样记下我说的话和情绪、outsider 的回应
  async function buildDiaryMd(s, msgs) {
    const head = msgs[0]?.created_at
      ? fmtDate(msgs[0].created_at)
      : fmtDate(new Date().toISOString());
    let md = `# ${s.title || "新会话"}\n\n`;
    md += `> 记录于 ${head}　·　共 ${msgs.length} 条　·　outsider 陪我记下的一段\n\n---\n\n`;
    for (const m of msgs) {
      const who =
        m.role === "user"
          ? "我"
          : m.kind === "analyze"
            ? "outsider（镜片剖析）"
            : "outsider";
      md += `### ${fmtHM(m.created_at)}　${who}\n\n`;
      for (const p of m.images || []) {
        const durl = await imageToDataUrl(p);
        md += durl ? `![图片](${durl})\n\n` : "";
      }
      md += `${m.content.trim()}\n\n`;
    }
    md += `---\n\n*这一刻被记录下来了，它真实发生过。*\n`;
    return md;
  }

  async function exportDiary(s) {
    try {
      const res = await fetch(`/api/sessions/${s.id}/messages`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (!data.messages.length) {
        alert("这个会话还没有内容，先聊几句再把它记下来吧。");
        return;
      }
      const md = await buildDiaryMd(s, data.messages);
      const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${safeFileName(s.title)}_${fmtDate(
        data.messages[0].created_at
      )}.md`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      alert("导出失败：" + err.message);
    }
  }

  /* ---------------- 剖析报告导出长图（纯 Canvas 手绘，无外部依赖） ---------------- */

  // 把一段文字切成可独立测量的“显示单元”：中文/全角按单字、英文按词、空格独立
  function mdUnits(text, style) {
    const units = [];
    let buf = "";
    const mk = (s) => ({
      s,
      bold: !!style.bold,
      italic: !!style.italic,
      code: !!style.code,
    });
    const push = () => {
      if (buf) units.push(mk(buf));
      buf = "";
    };
    for (const ch of text) {
      if (/\s/.test(ch)) {
        push();
        units.push(mk(ch));
      } else if (
        /[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef\u2000-\u206f\u2500-\u257f]/.test(ch)
      ) {
        // 中文、全角符号、破折号/书名号等框线类字符，逐字成块，保证折行不拆词义
        push();
        units.push(mk(ch));
      } else {
        buf += ch; // 英文/数字攒成词，折行时整体换行
      }
    }
    push();
    return units;
  }

  // 解析行内 **粗体** *斜体* `代码`，产出带样式标记的单元流
  function inlineUnits(text) {
    const out = [];
    const re = /\*\*(.+?)\*\*|`([^`]+)`|\*([^*]+)\*/g;
    let last = 0;
    let m;
    while ((m = re.exec(text))) {
      if (m.index > last) out.push(...mdUnits(text.slice(last, m.index), {}));
      if (m[1]) out.push(...mdUnits(m[1], { bold: true }));
      else if (m[2]) out.push(...mdUnits(m[2], { code: true }));
      else out.push(...mdUnits(m[3], { italic: true }));
      last = re.lastIndex;
    }
    if (last < text.length) out.push(...mdUnits(text.slice(last), {}));
    return out;
  }

  // 把原始 markdown 切成块：段落 / 列表项 / 引用 / 标题 / 分隔线
  function analyzeBlocks(raw) {
    const blocks = [];
    let para = [];
    const flush = () => {
      if (para.length) {
        blocks.push({ type: "p", text: para.join("\n").trim() });
        para = [];
      }
    };
    for (const line of raw.split("\n")) {
      const t = line.trim();
      if (!t) {
        flush();
        continue;
      }
      if (/^-{3,}$/.test(t)) {
        flush();
        blocks.push({ type: "hr" });
        continue;
      }
      if (/^#{1,4}\s+/.test(t)) {
        flush();
        blocks.push({ type: "h", text: t.replace(/^#+\s*/, "") });
        continue;
      }
      if (/^>\s?/.test(t)) {
        flush();
        blocks.push({ type: "quote", text: t.replace(/^>\s?/, "") });
        continue;
      }
      const li = t.match(/^\s*(?:[-*•·]|\d+[.、)])\s*(.*)$/);
      if (li) {
        flush();
        blocks.push({ type: "li", text: (li[1] || "").trim() });
        continue;
      }
      para.push(t);
    }
    flush();
    return blocks;
  }

  // **加粗标题：** 打头的段落当小节标题处理，放大字号、用强调色
  function isSubhead(text) {
    const m = text.match(/^\*\*(.+?)\*\*/);
    return !!(m && /[：:]$/.test(m[1]));
  }

  function exportReportImage(bubble) {
    const raw = bubble._rawMarkdown || "";
    if (!raw.trim()) return;

    const dpr = 2;
    const W = 840;
    const pagePad = 26; // 页面底色留白
    const cardPadX = 58; // 卡片左右内边距
    const cardPadTop = 46;
    const headerH = 150; // 报告头部（标题+副标题+分隔线）
    const footerH = 96; // 页脚区
    const cardW = W - pagePad * 2;
    const contentW = cardW - cardPadX * 2;

    // 报告配色：暖白纸面 + 深墨正文 + 蓝强调色（导出图固定浅色，不随页面主题变）
    const C = {
      page: "#ece7de",
      card: "#fbf9f4",
      border: "#e4ded2",
      ink: "#2c3038",
      soft: "#8a8f99",
      accent: "#5b6ee0",
      accentSoft: "#c9d0f0",
      line: "#e8e4da",
    };
    const baseFace = '"PingFang SC","Microsoft YaHei","Segoe UI",sans-serif';
    const monoFace = '"Cascadia Mono","SF Mono",Consolas,monospace';

    const blockStyle = (b) => {
      if (b.type === "hr") return { size: 0, lh: 24, gap: 4, indent: 0 };
      if (b.type === "h")
        return { size: 20, lh: 38, gap: 14, indent: 0, bold: true, color: C.accent };
      if (b.type === "quote")
        return { size: 16, lh: 30, gap: 12, indent: 28, color: C.soft, quote: true };
      if (b.type === "li")
        return { size: 16, lh: 30, gap: 8, indent: 28, color: C.ink };
      if (isSubhead(b.text))
        return { size: 18, lh: 34, gap: 14, indent: 0, color: C.accent };
      return { size: 17, lh: 32, gap: 10, indent: 0, color: C.ink };
    };

    const setFont = (ctx, size, u) => {
      ctx.font =
        `${u.italic ? "italic " : ""}${u.bold ? "700" : "400"} ${size}px ` +
        (u.code ? monoFace : baseFace);
    };

    // 单块折行：段内显式换行强断行，超出宽度再软折行
    function wrapBlock(ctx, b, st) {
      const maxW = contentW - st.indent;
      const lines = [];
      for (const seg of b.text.split("\n")) {
        const units = inlineUnits(seg);
        let cur = [];
        let curW = 0;
        const pushLine = () => {
          lines.push({ units: cur, width: curW });
          cur = [];
          curW = 0;
        };
        for (const u of units) {
          setFont(ctx, st.size, u);
          const w = ctx.measureText(u.s).width;
          if (cur.length && curW + w > maxW) pushLine();
          cur.push(u);
          curW += w;
        }
        pushLine();
      }
      return lines;
    }

    // 量算总高度
    const ctx = document.createElement("canvas").getContext("2d");
    const laid = [];
    for (const b of analyzeBlocks(raw)) {
      const st = blockStyle(b);
      const lines = b.type === "hr" ? [] : wrapBlock(ctx, b, st);
      const bodyH = lines.length ? lines.reduce((a, l) => a + st.lh, 0) : st.lh;
      laid.push({ b, st, lines, bodyH });
    }
    const totalBody = laid.reduce((a, l) => a + l.bodyH + l.st.gap, 0);
    const H = Math.ceil(
      pagePad * 2 + cardPadTop + headerH + totalBody + footerH
    );

    // 正式绘制
    const cv = document.createElement("canvas");
    cv.width = W * dpr;
    cv.height = H * dpr;
    const g = cv.getContext("2d");
    g.scale(dpr, dpr);

    g.fillStyle = C.page;
    g.fillRect(0, 0, W, H);

    // 卡片（圆角）
    const cardX = pagePad;
    const cardY = pagePad;
    const cardH = H - pagePad * 2;
    const r = 18;
    g.beginPath();
    g.moveTo(cardX + r, cardY);
    g.arcTo(cardX + cardW, cardY, cardX + cardW, cardY + r, r);
    g.arcTo(cardX + cardW, cardY + cardH, cardX + cardW - r, cardY + cardH, r);
    g.arcTo(cardX, cardY + cardH, cardX + r, cardY + cardH, r);
    g.arcTo(cardX, cardY, cardX + cardW, cardY, r);
    g.closePath();
    g.fillStyle = C.card;
    g.fill();
    g.strokeStyle = C.border;
    g.lineWidth = 1;
    g.stroke();

    const x0 = cardX + cardPadX;
    let y = cardY + cardPadTop;

    // 头部：标题 + 副标题 + 分隔线
    g.textBaseline = "alphabetic";
    g.fillStyle = C.accent;
    g.font = `700 26px ${baseFace}`;
    g.fillText("◈ 镜片剖析报告", x0, y + 24);
    const subTitle = topbarTitle.textContent || "OutSider";
    const dNow = new Date();
    const pad2n = (n) => String(n).padStart(2, "0");
    const stamp = `${dNow.getFullYear()}-${pad2n(dNow.getMonth() + 1)}-${pad2n(
      dNow.getDate()
    )} ${pad2n(dNow.getHours())}:${pad2n(dNow.getMinutes())}`;
    g.fillStyle = C.soft;
    g.font = `400 13px ${baseFace}`;
    g.fillText(`${subTitle}　·　生成于 ${stamp}`, x0, y + 48);
    g.strokeStyle = C.line;
    g.lineWidth = 1;
    g.beginPath();
    g.moveTo(x0, y + 70);
    g.lineTo(x0 + contentW, y + 70);
    g.stroke();
    y += headerH;

    // 正文块
    for (const { b, st, lines, bodyH } of laid) {
      if (b.type === "hr") {
        g.strokeStyle = C.line;
        g.beginPath();
        g.moveTo(x0, y + st.lh / 2);
        g.lineTo(x0 + contentW, y + st.lh / 2);
        g.stroke();
        y += st.lh;
        continue;
      }
      const startX = x0 + st.indent;
      for (const line of lines) {
        if (b.type === "quote") {
          // 引用：左侧竖线
          g.fillStyle = C.accentSoft;
          g.fillRect(startX - 14, y + 2, 3, st.lh - 6);
        }
        let cx = startX;
        for (const u of line.units) {
          setFont(g, st.size, u);
          g.fillStyle = u.bold ? (st.color === C.ink ? C.ink : st.color) : st.color;
          g.fillText(u.s, cx, y + st.size * 1.25);
          cx += g.measureText(u.s).width;
        }
        y += st.lh;
      }
      y += st.gap;
    }

    // 页脚
    y += 16;
    g.strokeStyle = C.line;
    g.beginPath();
    g.moveTo(x0, y);
    g.lineTo(x0 + contentW, y);
    g.stroke();
    g.fillStyle = C.soft;
    g.font = `400 13px ${baseFace}`;
    g.fillText("OutSider · 镜片剖析 · 一张看得见自己的图", x0, y + 26);

    // 下载
    const a = document.createElement("a");
    a.download = `剖析报告_${pad2n(dNow.getMonth() + 1)}${pad2n(
      dNow.getDate()
    )}_${pad2n(dNow.getHours())}${pad2n(dNow.getMinutes())}.png`;
    a.href = cv.toDataURL("image/png");
    document.body.appendChild(a);
    a.click();
    a.remove();

    // 按钮给个短暂的完成反馈
    const btn = bubble._exportBtn;
    if (btn) {
      const old = btn.textContent;
      btn.textContent = "已导出 ✓";
      btn.disabled = true;
      setTimeout(() => {
        btn.textContent = old;
        btn.disabled = false;
      }, 1500);
    }
  }

  async function loadSessions(selectId = null) {
    const res = await fetch("/api/sessions");
    const data = await res.json();
    sessionListEl.innerHTML = "";
    data.sessions.forEach((s) => {
      const item = document.createElement("div");
      item.dataset.sid = s.id;
      item.className = "session-item" + (s.id === currentSessionId ? " active" : "");
      item.innerHTML = `
        ${s.pinned_at ? `<span class="pin-flag" title="已置顶">${ICON.pin}</span>` : ""}
        <span class="title">${escapeHtml(s.title || "新会话")}</span>
        <button class="session-more" title="更多操作" type="button">⋯</button>`;
      item.onclick = (e) => {
        if (e.target.closest(".session-more")) return;
        openSession(s.id);
      };
      item.querySelector(".session-more").onclick = (e) => {
        e.stopPropagation();
        const sameOpen =
          menuEl.classList.contains("open") && menuSession && menuSession.id === s.id;
        closeSessionMenu();
        if (!sameOpen) openSessionMenu(s, e.currentTarget);
      };
      sessionListEl.appendChild(item);
    });
    if (selectId) currentSessionId = selectId;
    // 打开已有会话时，顶栏同步显示它被概括后的真实标题
    const current = data.sessions.find((x) => x.id === currentSessionId);
    if (current) topbarTitle.textContent = current.title;
  }

  async function openSession(sid) {
    if (streaming) return;
    currentSessionId = sid;
    analyzeBtn.disabled = false;
    const res = await fetch(`/api/sessions/${sid}/messages`);
    const data = await res.json();
    messagesEl.querySelectorAll(".msg-row").forEach((n) => n.remove());
    if (!data.messages.length) {
      welcomeEl.style.display = "flex";
    } else {
      welcomeEl.style.display = "none";
      data.messages.forEach((m) =>
        addMessage(m.role, m.content, m.images || [], m.kind || "normal")
      );
    }
    // 顶栏标题用模型概括的真实标题，由随后的 loadSessions() 统一设置
    loadSessions();
    sidebar.classList.remove("open");
  }

  function newSession() {
    if (streaming) return;
    currentSessionId = null;
    analyzeBtn.disabled = true;
    messagesEl.querySelectorAll(".msg-row").forEach((n) => n.remove());
    welcomeEl.style.display = "flex";
    topbarTitle.textContent = "新对话";
    loadSessions();
    sidebar.classList.remove("open");
    inputEl.focus();
  }

  /* ---------------- 发送 + SSE 流式接收 ---------------- */

  async function send() {
    const text = inputEl.value.trim();
    const images = pendingImages.map((p) => p.path);
    if ((!text && !images.length) || streaming) return;

    inputEl.value = "";
    pendingImages = [];
    renderImgBar();
    autoGrow();
    addMessage("user", text, images);
    topbarTitle.textContent = currentSessionId
      ? topbarTitle.textContent
      : text.slice(0, 20) || "图片";

    const bubble = addMessage("ai", "");
    await streamReply(bubble, {
      message: text,
      session_id: currentSessionId,
      deep_think: deepThink,
      web_search: webSearch,
      images,
    });
  }

  // 「剖析对话」：不发新消息，让后端汇总当前会话全部用户发言出会诊报告
  async function analyzeConversation() {
    if (streaming || !currentSessionId) return;
    const bubble = addMessage("ai", "", [], "analyze");
    await streamReply(bubble, {
      message: "",
      session_id: currentSessionId,
      deep_think: deepThink,
      analyze: true,
      web_search: false,
      images: [],
    });
  }

  // 普通对话与剖析共用的 SSE 流式接收：body 即 /api/chat 请求体
  async function streamReply(bubble, body) {
    let full = "";
    // 深度思考折叠块（收到第一段思考流时才创建）
    let thinkBlock = null,
      thinkBody = null,
      thinkTitle = null,
      thinkText = "";
    // done 收到即视为业务完成；isNewSession=本轮新建会话（标题稍后由后台生成）
    let finishedNormally = false,
      isNewSession = false,
      forceCloseTimer = null;
    const thinkStart = Date.now();

    const ensureThinkBlock = () => {
      if (thinkBlock) return;
      thinkBlock = document.createElement("div");
      thinkBlock.className = "think-block thinking open";
      thinkBlock.innerHTML = `
        <button class="think-head" type="button">
          <span class="think-dot"></span>
          <span class="think-title">深度思考中…</span>
          <span class="think-arrow">▾</span>
        </button>
        <div class="think-body"></div>`;
      thinkTitle = thinkBlock.querySelector(".think-title");
      thinkBody = thinkBlock.querySelector(".think-body");
      thinkBlock.querySelector(".think-head").onclick = () =>
        thinkBlock.classList.toggle("open");
      // 思考块位于正文气泡上方
      bubble.parentElement.insertBefore(thinkBlock, bubble);
    };

    const finishThinking = (stopped = false) => {
      if (!thinkBlock || !thinkBlock.classList.contains("thinking")) return;
      thinkBlock.classList.remove("thinking");
      thinkBlock.classList.remove("open");
      thinkTitle.textContent = stopped
        ? "思考已停止"
        : `已深度思考（用时 ${Math.max(
            1,
            Math.round((Date.now() - thinkStart) / 1000)
          )} 秒）`;
    };

    streaming = true;
    sendBtn.classList.add("hidden");
    stopBtn.classList.remove("hidden");
    thinkBtn.disabled = true;
    analyzeBtn.disabled = true;
    imgBtn.disabled = true;
    abortCtrl = new AbortController();

    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: abortCtrl.signal,
      });

      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        // SSE 事件以空行分隔
        const parts = buffer.split("\n\n");
        buffer = parts.pop();
        for (const part of parts) {
          const line = part.split("\n").find((l) => l.startsWith("data: "));
          if (!line) continue;
          const evt = JSON.parse(line.slice(6));

          if (evt.type === "session") {
            currentSessionId = evt.session_id;
            isNewSession = true;
          } else if (evt.type === "thinking") {
            ensureThinkBlock();
            thinkText += evt.content;
            thinkBody.textContent = thinkText;
            if (thinkBlock.classList.contains("open")) scrollToBottom();
          } else if (evt.type === "token") {
            // 正文开始，思考阶段结束：自动折叠并显示耗时
            if (thinkBlock) finishThinking(false);
            full += evt.content;
            appendStreaming(bubble, full, false);
          } else if (evt.type === "done") {
            if (thinkBlock) finishThinking(false);
            appendStreaming(bubble, full, true);
            if (body.analyze && bubble._exportBtn) {
              bubble._rawMarkdown = full;
              bubble._exportBtn.disabled = false;
            }
            finishedNormally = true;
            // 正常后端在 done 后立即关连接；若 5 秒仍未关（收尾卡死等），
            // 强制取消读取让按钮复位，不再被一条僵死连接锁死 UI
            forceCloseTimer = setTimeout(() => {
              try {
                reader.cancel();
              } catch (e) {}
            }, 5000);
          } else if (evt.type === "notice") {
            // 截断等服务端提示：气泡下方一行灰字，不写进气泡正文
            const note = document.createElement("div");
            note.className = "msg-notice";
            note.textContent = "⚠ " + evt.content;
            bubble.closest(".msg-col").appendChild(note);
          } else if (evt.type === "title") {
            // 模型概括出的会话标题：替换掉首轮的原话占位（侧栏在流结束后整体刷新）
            topbarTitle.textContent = evt.content;
          } else if (evt.type === "error") {
            if (thinkBlock) finishThinking(true);
            bubble.classList.add("error");
            bubble.textContent = "生成出错：" + evt.content;
          }
        }
      }
      if (forceCloseTimer) clearTimeout(forceCloseTimer);
      if (bubble.classList.contains("md") && !bubble.classList.contains("error")) {
        appendStreaming(bubble, full, true);
      }
      await loadSessions();
      // 首轮标题由后端 done 之后的后台任务生成写库（免费模型可能要 10 秒上下），
      // 分两次延迟补刷侧栏/顶栏；loadSessions 幂等，刷到就收手也无副作用
      if (finishedNormally && isNewSession && !body.analyze) {
        [4500, 11000].forEach((ms) =>
          setTimeout(() => {
            if (!streaming) loadSessions();
          }, ms)
        );
      }
    } catch (err) {
      if (forceCloseTimer) clearTimeout(forceCloseTimer);
      if (finishedNormally) {
        // done 已收到后的强制收尾：连接残余中断，静默处理，不报错、不覆盖报告
        if (bubble.classList.contains("md")) appendStreaming(bubble, full, true);
      } else if (err.name === "AbortError") {
        if (thinkBlock) finishThinking(true);
        appendStreaming(bubble, full + "\n\n_（已停止生成）_", true);
        if (body.analyze && bubble._exportBtn) {
          bubble._rawMarkdown = full;
          bubble._exportBtn.disabled = false;
        }
      } else {
        if (thinkBlock) finishThinking(true);
        bubble.classList.add("error");
        bubble.textContent = "请求失败：" + err.message;
      }
    } finally {
      streaming = false;
      abortCtrl = null;
      sendBtn.classList.remove("hidden");
      stopBtn.classList.add("hidden");
      thinkBtn.disabled = false;
      // 剖析必须基于已有会话：空会话（新对话）下保持禁用
      analyzeBtn.disabled = !currentSessionId;
      imgBtn.disabled = false;
      inputEl.focus();
    }
  }

  /* ---------------- 图片：选择 / 粘贴 / 拖拽 → 压缩 → 上传 → 缩略图 ---------------- */

  // 浏览器端压缩：最长边 1280、jpeg 0.82，手机直出大图也能压到几百 KB
  function compressImage(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        const max = 1280;
        let { width, height } = img;
        if (width > max || height > max) {
          if (width >= height) {
            height = Math.round((height * max) / width);
            width = max;
          } else {
            width = Math.round((width * max) / height);
            height = max;
          }
        }
        const canvas = document.createElement("canvas");
        canvas.width = width;
        canvas.height = height;
        canvas.getContext("2d").drawImage(img, 0, 0, width, height);
        URL.revokeObjectURL(url);
        resolve(canvas.toDataURL("image/jpeg", 0.82));
      };
      img.onerror = () => {
        URL.revokeObjectURL(url);
        reject(new Error("图片读取失败"));
      };
      img.src = url;
    });
  }

  function renderImgBar() {
    imgBar.innerHTML = "";
    pendingImages.forEach((im, idx) => {
      const cell = document.createElement("div");
      cell.className = "img-cell";
      const pic = document.createElement("img");
      pic.src = im.url;
      pic.alt = "";
      const del = document.createElement("button");
      del.type = "button";
      del.className = "img-del";
      del.title = "移除";
      del.textContent = "×";
      del.onclick = () => {
        pendingImages.splice(idx, 1);
        renderImgBar();
      };
      cell.appendChild(pic);
      cell.appendChild(del);
      imgBar.appendChild(cell);
    });
    imgBar.classList.toggle("hidden", pendingImages.length === 0);
  }

  // TXT 直接读成文本，附在输入框里（发送前仍可编辑），单文件上限 200KB
  const MAX_TXT_BYTES = 200 * 1024;
  async function appendTextFile(file) {
    if (file.size > MAX_TXT_BYTES) {
      alert(`${file.name} 超过 200KB，先删减一下再发吧。`);
      return;
    }
    let text;
    try {
      text = await file.text();
    } catch {
      alert(`${file.name} 读取失败`);
      return;
    }
    const block = `—— 文件：${file.name} ——\n${text.replace(/\s+$/, "")}\n—— 文件结束 ——`;
    const prev = inputEl.value.replace(/\s+$/, "");
    inputEl.value = prev ? prev + "\n\n" + block : block;
    autoGrow();
  }

  async function processFiles(fileList) {
    if (streaming) return;
    const files = [...fileList];
    const imageFiles = files
      .filter((f) => f.type.startsWith("image/"))
      .slice(0, MAX_IMAGES - pendingImages.length);
    const textFiles = files.filter(
      (f) => f.type === "text/plain" || /\.txt$/i.test(f.name)
    );
    if (
      files.filter((f) => f.type.startsWith("image/")).length > imageFiles.length
    ) {
      alert(`最多附带 ${MAX_IMAGES} 张图片`);
    }
    for (const file of imageFiles) {
      let dataUrl;
      try {
        dataUrl = await compressImage(file);
      } catch (err) {
        alert(err.message);
        continue;
      }
      try {
        const res = await fetch("/api/upload", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ image: dataUrl }),
        });
        if (!res.ok) {
          alert("图片上传失败：" + (await res.text()));
          continue;
        }
        const { path } = await res.json();
        pendingImages.push({ path, url: dataUrl });
      } catch (err) {
        alert("图片上传失败：" + err.message);
      }
    }
    for (const file of textFiles) await appendTextFile(file);
    renderImgBar();
  }

  imgBtn.onclick = () => imgInput.click();
  imgInput.onchange = () => {
    processFiles(imgInput.files);
    imgInput.value = "";
  };
  // 在输入框里 Ctrl+V 贴图
  inputEl.addEventListener("paste", (e) => {
    const files = [...(e.clipboardData?.files || [])].filter((f) =>
      f.type.startsWith("image/")
    );
    if (files.length) {
      e.preventDefault();
      processFiles(files);
    }
  });

  // 把文件直接拖进输入框：边框高亮 + 居中提示，松开即添加
  let dragDepth = 0;
  const setDragOver = (on) => {
    inputWrap.classList.toggle("drag-over", on);
    dropHint.classList.toggle("hidden", !on);
  };
  inputWrap.addEventListener("dragenter", (e) => {
    e.preventDefault();
    dragDepth++;
    setDragOver(true);
  });
  inputWrap.addEventListener("dragover", (e) => e.preventDefault());
  inputWrap.addEventListener("dragleave", () => {
    if (--dragDepth <= 0) {
      dragDepth = 0;
      setDragOver(false);
    }
  });
  inputWrap.addEventListener("drop", (e) => {
    e.preventDefault();
    dragDepth = 0;
    setDragOver(false);
    processFiles(e.dataTransfer?.files || []);
  });

  /* ---------------- 输入框行为 ---------------- */

  function autoGrow() {
    inputEl.style.height = "auto";
    inputEl.style.height = Math.min(inputEl.scrollHeight, 200) + "px";
  }

  inputEl.addEventListener("input", autoGrow);
  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send();
    }
  });
  sendBtn.onclick = send;
  stopBtn.onclick = () => abortCtrl && abortCtrl.abort();
  $("newChatBtn").onclick = newSession;
  const isMobile = () => window.matchMedia("(max-width: 720px)").matches;
  $("menuBtn").onclick = () => {
    // 宽屏：取消常驻收起；窄屏：滑出覆盖层
    appEl.classList.remove("sidebar-collapsed");
    sidebar.classList.add("open");
  };
  $("sidebarClose").onclick = () => {
    // 窄屏：滑回；宽屏：整栏收起（由 ☰ 唤回）
    sidebar.classList.remove("open");
    if (!isMobile()) appEl.classList.add("sidebar-collapsed");
  };

  /* ---------------- 深度思考开关 ---------------- */

  function renderThinkBtn() {
    thinkBtn.classList.toggle("active", deepThink);
  }
  thinkBtn.onclick = () => {
    if (streaming) return;
    if (!deepThink) {
      // 启用前明确告知成本（用户要求）
      const ok = confirm(
        "开启深度思考后，将使用更强的推理模型，分析更深入、回复也更长，\n但会消耗更多 Token，等待时间更久。\n\n确定开启吗？"
      );
      if (!ok) return;
      deepThink = true;
      localStorage.setItem("outs_deep_think", "1");
    } else {
      deepThink = false;
      localStorage.setItem("outs_deep_think", "0");
    }
    renderThinkBtn();
  };
  renderThinkBtn();

  /* ---------------- 剖析对话（一次性会诊，不是持续模式） ---------------- */

  analyzeBtn.onclick = analyzeConversation;
  // 初始无会话：按钮禁用，首条消息发出后自动启用（见 streamReply 的 finally）
  analyzeBtn.disabled = true;

  /* ---------------- 网络搜索开关 ---------------- */

  function renderWebBtn() {
    webBtn.classList.toggle("active", webSearch);
  }
  webBtn.onclick = () => {
    if (streaming) return;
    webSearch = !webSearch;
    localStorage.setItem("outs_web_search", webSearch ? "1" : "0");
    renderWebBtn();
  };
  renderWebBtn();

  /* ---------------- 设置面板（更换 API / 模型；搜索引擎固定豆包不在此配置） ---------------- */

  const settingsModal = $("settingsModal");
  const settingsBtn = $("settingsBtn");
  const settingsClose = $("settingsClose");
  const settingsSaveBtn = $("settingsSaveBtn");
  const settingsTestBtn = $("settingsTestBtn");
  const setBaseUrl = $("setBaseUrl");
  const setApiKey = $("setApiKey");
  const setModel = $("setModel");
  const setThinkModel = $("setThinkModel");
  const setTestResult = $("setTestResult");

  function openSettings() {
    settingsModal.classList.remove("hidden");
    setTestResult.textContent = "读取中…";
    fetch("/api/settings")
      .then((r) => r.json())
      .then((s) => {
        setBaseUrl.value = s.LLM_BASE_URL || "";
        setApiKey.value = s.LLM_API_KEY || "";
        setModel.value = s.MODEL || "";
        setThinkModel.value = s.THINK_MODEL || "";
        setTestResult.textContent = "";
      })
      .catch(() => (setTestResult.textContent = "读取设置失败"));
  }
  settingsBtn.onclick = openSettings;
  settingsClose.onclick = () => settingsModal.classList.add("hidden");
  settingsModal.onclick = (e) => {
    if (e.target === settingsModal) settingsModal.classList.add("hidden");
  };

  settingsSaveBtn.onclick = async () => {
    const payload = {
      settings: {
        LLM_BASE_URL: setBaseUrl.value.trim(),
        MODEL: setModel.value.trim(),
        THINK_MODEL: setThinkModel.value.trim(),
      },
    };
    // API Key 留空 = 保持原值，不覆盖
    if (setApiKey.value.trim()) payload.settings.LLM_API_KEY = setApiKey.value.trim();
    try {
      const r = await fetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      setTestResult.textContent = r.ok ? "已保存，立即生效。" : "保存失败";
    } catch {
      setTestResult.textContent = "保存失败（网络错误）";
    }
  };

  settingsTestBtn.onclick = async () => {
    if (!setBaseUrl.value.trim() || !setApiKey.value.trim() || !setModel.value.trim()) {
      setTestResult.textContent = "请先填完整 API 地址、Key 和模型";
      return;
    }
    setTestResult.textContent = "测试中…";
    try {
      const r = await fetch("/api/settings/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          base_url: setBaseUrl.value.trim(),
          api_key: setApiKey.value.trim(),
          model: setModel.value.trim(),
        }),
      });
      const j = await r.json();
      setTestResult.textContent = j.ok
        ? `连接成功（${j.latency_ms}ms）：${j.reply}`
        : `连接失败：${j.error}`;
    } catch {
      setTestResult.textContent = "连接失败（网络错误）";
    }
  };

  /* ---------------- 初始化 ---------------- */
  loadSessions();
  inputEl.focus();
})();

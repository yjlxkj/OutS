# OutSider

一个本地运行的 AI 对话应用。自建混合检索 RAG、SSE 流式对话、双层长对话记忆与多模型容灾，
打包为**单文件 exe**，双击即用，无需联网部署、无需安装依赖。

> 面向情绪倾诉场景：接入哲学 / 心理学 / 美学知识库，用不同思想家的「镜片」帮用户看见自己的视角盲区。

---

## 截图

**多模态对话**（上传图片 + 深度思考，思考用时实时显示）与**设置面板**（API 配置热生效，支持任意 OpenAI 兼容接口）：

<table>
  <tr>
    <td width="62%"><img src="docs/screenshot-image-chat.png" alt="多模态对话：上传图片 + 深度思考" /></td>
    <td width="38%"><img src="docs/screenshot-settings.png" alt="设置面板：配置热生效" /></td>
  </tr>
</table>

**「剖析对话」**：汇总用户全部原话，按「事实分层 → 动机考古 → 一致镜 → 相反镜 → 两镜对质」生成结构化会诊报告：

<table>
  <tr>
    <td width="50%"><img src="docs/screenshot-analysis-report-1.png" alt="剖析报告 1" /></td>
    <td width="50%"><img src="docs/screenshot-analysis-report-2.png" alt="剖析报告 2" /></td>
  </tr>
</table>

报告可一键导出为长图分享：

![剖析报告长图导出](docs/screenshot-analysis-report-export.png)

---

## 功能

- **混合检索 RAG** — 关键词 2-gram 与 Embedding 语义向量双路召回，RRF 排名融合；40 题评测集 **Recall@5 85%**
- **SSE 流式对话** — `token / thinking / done / error / notice` 事件分流，思考过程与正式回复分离展示
- **双层长对话记忆** — 近 10 条原文窗口 + 掉出窗口的旧消息增量浓缩为滚动摘要，摘要同时参与检索
- **多模态** — 前端 canvas 压缩上传，后端校验 base64 与文件头 magic bytes；历史图片按预算裁剪控 token
- **深度思考档** — 接入 `thinking` + `reasoning_effort`，思考过程实时可见
- **多模型容灾** — 429 限流自动降级备用模型；普通 / 视觉 / 思考三套模型路由
- **联网搜索** — 与供应商解耦的 `SearchProvider` 协议，内置豆包 / 博查 / 智谱三套实现，改配置即切换
- **配置热生效** — 配置存 SQLite，页面内换 API / 模型 / 搜索源无需重启
- **剖析对话** — 抽取用户全部原话生成结构化会诊报告，可一键导出为长图
- **单文件交付** — PyInstaller 打包，只读资源与可写数据目录分离

---

## 快速开始

### 方式一：直接运行 exe（推荐）

下载 `dist/outsider/` 整个目录，双击 `outsider.exe`。浏览器会自动打开。

首次使用请在页面「设置」面板填入模型 API Key（或编辑 exe 同级的 `config.env`）。

### 方式二：从源码运行

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# 配置密钥
copy config.env.example config.env   # 然后编辑 config.env

python run.py
```

启动后访问 http://127.0.0.1:8001

### 前端开发（可选）

交付版前端是零构建依赖的原生单页（`frontend/app.js`）。
另有一份 Vue 3 + Vite 的组件化重构版：

```bash
cd frontend/vite
npm install
npm run dev      # 开发服务器 5173，自动代理 /api 到 8001
npm run build    # 产物输出到 frontend/dist，由后端静态挂载
```

---

## 打包

```bash
.venv\Scripts\python.exe -m PyInstaller outsider.spec --noconfirm --clean
```

产物在 `dist/outsider/`。只读资源（前端 / 提示词 / 知识库）打进 `_MEIPASS`，
可写数据（`config.env`、`data/`）留在 exe 同级目录，升级替换 exe 不丢数据。

---

## 项目结构

```
OutSider/
├── run.py                  一键启动入口（打包后即 exe）
├── outsider.spec           PyInstaller 打包配置
├── config.env.example      配置模板
├── backend/
│   ├── agent.py            Agent 主循环：提示词 + 记忆 + RAG → 流式回复
│   ├── retriever.py        混合检索器（关键词 2-gram + 向量 + RRF 融合）
│   ├── llm.py              OpenAI 兼容流式客户端（模型路由 + 429 降级）
│   ├── search.py           联网搜索 Provider 抽象与三套实现
│   ├── db.py               SQLite 会话 / 消息 / 滚动摘要 / 配置存储
│   ├── config.py           全局配置（含打包路径解析、热加载）
│   └── routers/chat.py     HTTP 接口与 SSE 事件流
├── frontend/
│   ├── app.js              原生 JS 交付版前端（约 1,200 行）
│   ├── index.html
│   ├── style.css
│   └── vite/               Vue 3 + Vite 组件化重构版
├── prompts/                外置提示词（人格 / 剖析 / 摘要 / 标题）
├── kb/                     知识库（哲学 / 心理学 / 输出风格 / 美学）
└── eval/                   RAG 检索评测（40 题 Recall@5）
```

---

## RAG 评测

```bash
.venv\Scripts\python.exe eval\eval_rag.py
```

对 40 道测试题分别跑「纯关键词 / 纯向量 / 混合」三档，输出 Recall@5 对比与漏召回明细。

---

## 检索设计说明

**为什么用 RRF 而不是分数加权？**
关键词分与余弦相似度量纲不同（前者可上百、后者 ≤ 1），加权后必须再标定阈值，
阈值稍高就会误杀「语义相关但字面无关」的段落。实测加权方案 70% 反低于纯向量 85%。
RRF 只比较排名，天然归一化、免阈值：`final = w/(k+向量排名) + (1-w)/(k+关键词排名)`。

**为什么做主题强制注入？**
「焦虑 / 压力 / 逃避」这类通用词会把关系困境误配到「学业职业压力」等无关段落，
所以命中关系信号时强制召回依恋 / 追逃 / 课题分离段；命中虚无信号时强制召回
存在主义 / 行为激活段，避免只喂悲观底色。

---

## License

个人项目，供学习交流。

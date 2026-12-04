# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 打包配置：在项目根目录执行
#   .\.venv\Scripts\python.exe -m PyInstaller outsider.spec --noconfirm --clean
# 产物：dist\outsider\outsider.exe（双击运行）

from PyInstaller.utils.hooks import collect_submodules

hiddenimports = []
# uvicorn 的协议实现是运行时按字符串动态导入的，PyInstaller 静态分析扫不到
hiddenimports += collect_submodules("uvicorn")
hiddenimports += [
    "anyio._backends._asyncio",
    "httptools",
    "websockets",
    "watchfiles",
]

a = Analysis(
    ["run.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("frontend", "frontend"),
        ("prompts", "prompts"),
        ("kb", "kb"),
        ("config.env", "."),
    ],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["matplotlib", "numpy", "pandas", "PIL", "pytest", "tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="outsider",
    console=True,          # 保留控制台窗口：显示状态，关窗即停服务
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name="outsider",
)

"""一键启动：python run.py（打包后即双击 outsider.exe）。"""

import threading
import time
import webbrowser

import uvicorn

from backend.config import settings


def _open_browser_later(url: str, delay: float = 1.5) -> None:
    """服务起来后自动打开默认浏览器。"""
    def _open() -> None:
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_open, daemon=True).start()


def main() -> None:
    url = f"http://localhost:{settings.PORT}"
    print("=" * 56)
    print("  OutSider 已启动，浏览器马上自动打开。")
    print(f"  如果没打开，手动访问：{url}")
    print("  关掉这个黑窗口 = 停止服务。")
    print("=" * 56)
    _open_browser_later(url)
    # 直接传 app 对象：打包成 exe 后字符串导入路径可能解析不到
    from backend.main import app

    uvicorn.run(app, host=settings.HOST, port=settings.PORT, log_level="warning")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # 双击启动出错时留住窗口，让用户看得见报错
        print(f"\n启动失败：{exc}")
        try:
            input("\n按回车键关闭窗口……")
        except (EOFError, KeyboardInterrupt):
            pass
        raise

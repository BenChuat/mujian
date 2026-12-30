import argparse
import os
from pathlib import Path
import socket
import tempfile
import webbrowser


def main():
    parser = argparse.ArgumentParser(description="幕间离线放映助手")
    parser.add_argument("--package", type=Path, default=Path.cwd())
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--launch-url-file", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.no_browser and not args.launch_url_file:
        parser.error("--no-browser requires --launch-url-file")
    if not 0 <= args.port <= 65535:
        parser.error("端口号无效")

    with tempfile.TemporaryDirectory(prefix="mujian-session-") as scratch, socket.socket() as listener:
        # Each launcher has a separate DB and identity, including two launches of the same package.
        os.environ.update(DATA_DIR=scratch, BASE_URL="http://127.0.0.1", ADMIN_EMAIL="")
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("0.0.0.0", args.port))
        listener.listen(64)
        port = listener.getsockname()[1]
        import uvicorn
        from .server import create_service
        app, url = create_service(args.package.resolve(), port, scratch)
        if args.launch_url_file:
            fd = os.open(args.launch_url_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(url)
        if not args.no_browser and not webbrowser.open(url):
            print("请在此电脑的浏览器打开以下一次性网址：", url, flush=True)
        print("幕间离线放映已启动。请保持此窗口打开，放映结束后可关闭。", flush=True)
        config = uvicorn.Config(app, access_log=False, proxy_headers=False, log_level="warning",
                                loop="asyncio", ws="websockets", ws_max_size=16*1024**2)
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()

"""Start the two independent APIs and the local Studio without killing other processes."""

import http.server
import multiprocessing
import os
import socket
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "services" / "lore_service"))
sys.path.insert(0, str(ROOT / "services" / "story_service"))


def run_lore_service() -> None:
    from lore_app.main import app

    uvicorn.run(app, host="127.0.0.1", port=8001, log_level="info")


def run_story_service() -> None:
    from story_app.main import app

    uvicorn.run(app, host="127.0.0.1", port=8002, log_level="info")


class UIHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(ROOT / "ui"), **kwargs)

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, max-age=0")
        super().end_headers()


def run_ui_server() -> None:
    with http.server.ThreadingHTTPServer(("127.0.0.1", 3000), UIHandler) as server:
        server.serve_forever()


def port_available(port: int) -> bool:
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False


def wait_until_healthy(processes: list[multiprocessing.Process]) -> bool:
    paths = [
        "http://127.0.0.1:8001/health",
        "http://127.0.0.1:8002/health",
        "http://127.0.0.1:3000/",
    ]
    with httpx.Client(timeout=0.5, trust_env=False) as client:
        for _ in range(100):
            if not all(p.is_alive() for p in processes):
                return False
            try:
                if all(client.get(path).is_success for path in paths):
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    return False


def main() -> None:
    os.chdir(ROOT)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ports = [port for port in (8001, 8002, 3000) if not port_available(port)]
    if ports:
        print(f"Порты заняты: {ports}. Остановите только свои старые экземпляры приложения.")
        raise SystemExit(1)
    processes = [
        multiprocessing.Process(target=fn, daemon=True)
        for fn in (run_lore_service, run_story_service, run_ui_server)
    ]
    try:
        for p in processes:
            p.start()
        if not wait_until_healthy(processes):
            print("Не удалось запустить все сервисы. Проверьте сообщения выше.")
            raise SystemExit(1)
        print(f"Elex Plotter v2.6 — {ROOT}")
        print("Elex Plotter: http://127.0.0.1:3000/?v=2.6")
        print("Lore API: http://127.0.0.1:8001/docs; Story API: http://127.0.0.1:8002/docs")
        webbrowser.open("http://127.0.0.1:3000/?v=2.6")
        while all(p.is_alive() for p in processes):
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("Остановка Elex Plotter.")
    finally:
        for p in processes:
            if p.is_alive():
                p.terminate()
        for p in processes:
            if p.pid is not None:
                p.join(timeout=5)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()

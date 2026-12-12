import json
import platform
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
HTML_PATH = BASE_DIR / "index.html"
PNG_ICON_PATH = BASE_DIR / "ico.png"
ICO_ICON_PATH = BASE_DIR / "ico.ico"

SPEED_RE = re.compile(r"([\d.]+)\s+([KMG]?bits/sec)")
proc_lock = threading.Lock()
clients_lock = threading.Lock()
stop_event = threading.Event()
current_proc: subprocess.Popen | None = None
event_clients: list[queue.Queue[str]] = []


def get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(1.0)
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


def find_iperf3() -> str:
    if platform.system() == "Windows":
        for candidate in (BASE_DIR / "iperf3.exe", Path.cwd() / "iperf3.exe"):
            if candidate.exists():
                return str(candidate)
    return shutil.which("iperf3") or "iperf3"


def get_window_icon() -> str | None:
    if platform.system() == "Windows" and ICO_ICON_PATH.exists():
        return str(ICO_ICON_PATH)
    if PNG_ICON_PATH.exists():
        return str(PNG_ICON_PATH)
    return None


def broadcast(event_type: str, payload: dict) -> None:
    msg = f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
    with clients_lock:
        targets = list(event_clients)
    dead: list[queue.Queue[str]] = []
    for q in targets:
        try:
            q.put_nowait(msg)
        except Exception:
            dead.append(q)
    if dead:
        with clients_lock:
            for q in dead:
                if q in event_clients:
                    event_clients.remove(q)


def parse_mbps(line: str) -> float | None:
    if "sender" in line or "receiver" in line:
        return None
    m = SPEED_RE.search(line)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2)
    if unit.startswith("K"):
        return round(val / 1000.0, 2)
    if unit.startswith("G"):
        return round(val * 1000.0, 2)
    return round(val, 2)


def build_cmd(cfg: dict) -> list[str]:
    exe = find_iperf3()
    mode = cfg.get("mode", "client")
    port_raw = str(cfg.get("port", "5201")).strip()
    port = port_raw if port_raw.isdigit() else "5201"
    cmd = [exe, "-p", port]

    if mode == "server":
        cmd.append("-s")
        bind_ip = str(cfg.get("bind_ip", "")).strip()
        if bind_ip:
            cmd.extend(["-B", bind_ip])
        if cfg.get("one_off"):
            cmd.append("-1")
    else:
        host = str(cfg.get("host", "127.0.0.1")).strip() or "127.0.0.1"
        dur_raw = str(cfg.get("duration", "10")).strip()
        dur = dur_raw if dur_raw.isdigit() and int(dur_raw) > 0 else "10"
        streams_raw = str(cfg.get("streams", "1")).strip()
        streams = streams_raw if streams_raw.isdigit() and int(streams_raw) > 0 else "1"
        cmd.extend(["-c", host, "-t", dur, "-P", streams])
        if cfg.get("udp"):
            cmd.append("-u")
            bw = str(cfg.get("bandwidth", "")).strip()
            if bw:
                cmd.extend(["-b", bw])
        if cfg.get("reverse"):
            cmd.append("-R")
    return cmd


def stop_process() -> None:
    global current_proc
    with proc_lock:
        proc = current_proc
        current_proc = None
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass


def run_iperf_worker(cmd: list[str]) -> None:
    global current_proc
    broadcast("status", {"running": True, "cmd": " ".join(cmd)})
    broadcast("log", {"text": f"$ {' '.join(cmd)}\n"})

    creationflags = subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )
    except FileNotFoundError:
        broadcast("log", {"text": "ОШИБКА: iperf3 не найден. Установите iperf3 или положите iperf3.exe рядом.\n"})
        broadcast("status", {"running": False})
        return
    except Exception as exc:
        broadcast("log", {"text": f"ОШИБКА запуска: {exc}\n"})
        broadcast("status", {"running": False})
        return

    with proc_lock:
        current_proc = proc

    try:
        if proc.stdout is not None:
            for line in proc.stdout:
                broadcast("log", {"text": line})
                mbps = parse_mbps(line)
                if mbps is not None:
                    broadcast("speed", {"mbps": mbps})
    finally:
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except Exception:
                pass

    rc = proc.wait()
    with proc_lock:
        if current_proc is proc:
            current_proc = None

    broadcast("log", {"text": f"\n[Процесс завершён, код: {rc}]\n"})
    broadcast("status", {"running": False})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        pass

    def _send_json(self, data: dict, code: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            if not HTML_PATH.exists():
                self.send_error(404, "index.html not found")
                return
            html = HTML_PATH.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
        elif path == "/api/info":
            self._send_json({
                "ip": get_local_ip(),
                "os": platform.system(),
                "iperf3": find_iperf3(),
            })
        elif path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q: queue.Queue[str] = queue.Queue(maxsize=500)
            with clients_lock:
                event_clients.append(q)
            try:
                while not stop_event.is_set():
                    try:
                        msg = q.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    self.wfile.write(msg.encode("utf-8"))
                    self.wfile.flush()
            except Exception:
                pass
            finally:
                with clients_lock:
                    if q in event_clients:
                        event_clients.remove(q)
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw_body.decode("utf-8") or "{}")
        except Exception:
            body = {}

        if path == "/api/start":
            stop_process()
            cmd = build_cmd(body)
            threading.Thread(target=run_iperf_worker, args=(cmd,), daemon=True).start()
            self._send_json({"ok": True, "cmd": " ".join(cmd)})
        elif path == "/api/stop":
            stop_process()
            self._send_json({"ok": True})
        else:
            self.send_error(404)


def shutdown_all(server: ThreadingHTTPServer) -> None:
    stop_event.set()
    stop_process()
    threading.Thread(target=server.shutdown, daemon=True).start()


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()

    if "--browser" not in sys.argv:
        try:
            import webview

            icon_path = get_window_icon()
            window_kwargs = {
                "title": "iperf3 Symmetric GUI",
                "url": url,
                "width": 920,
                "height": 740,
                "background_color": "#0f111a",
            }
            window = webview.create_window(**window_kwargs)
            window.events.closing += lambda: shutdown_all(server)
            if icon_path:
                webview.start(icon=icon_path)
            else:
                webview.start()
            shutdown_all(server)
            return
        except Exception:
            pass

    print(f"Откройте в браузере: {url}", flush=True)
    try:
        import webbrowser
        webbrowser.open(url)
    except Exception:
        pass
    try:
        while not stop_event.is_set():
            stop_event.wait(0.5)
    except KeyboardInterrupt:
        shutdown_all(server)


if __name__ == "__main__":
    main()

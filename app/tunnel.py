import logging
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Dict, Optional

from app import database

logger = logging.getLogger("tunnel")
BASE_DIR = Path(__file__).resolve().parent.parent
PORTABLE_BIN = BASE_DIR / "bin" / "cloudflared.exe"


def get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def find_cloudflared() -> Optional[str]:
    if PORTABLE_BIN.exists():
        return str(PORTABLE_BIN)
    return shutil.which("cloudflared")


class TunnelManager:
    def __init__(self) -> None:
        self.proc: Optional[subprocess.Popen] = None
        self.public_url: str = ""
        self.running: bool = False
        self.last_error: str = ""
        self._lock = threading.Lock()
        self._watchdog_stop = threading.Event()
        self._watchdog_thread: Optional[threading.Thread] = None
        self._on_url_change = None

    def start(self, port: int = 8000) -> Dict[str, object]:
        with self._lock:
            if self.running and self.public_url:
                return self.status(port)

            exe = find_cloudflared()
            if not exe:
                self.last_error = "រកមិនឃើញ cloudflared.exe"
                return self.status(port)

            self.stop_unlocked()
            self.public_url = ""
            self.last_error = ""

            try:
                cmd = [
                    exe,
                    "tunnel",
                    "--no-autoupdate",
                    "--protocol",
                    "http2",
                    "--url",
                    f"http://127.0.0.1:{port}",
                ]
                self.proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.running = True
                threading.Thread(target=self._read_output, daemon=True).start()

                # Wait up to 12s for the https://*.trycloudflare.com URL
                for _ in range(48):
                    if self.public_url:
                        break
                    if self.proc.poll() is not None:
                        self.running = False
                        break
                    time.sleep(0.25)

                if self.public_url:
                    database.update_settings({"public_url": self.public_url})
            except Exception as exc:
                self.running = False
                self.last_error = str(exc)

            return self.status(port)

    def _read_output(self) -> None:
        if not self.proc or not self.proc.stdout:
            return
        url_re = re.compile(r"https://[a-zA-Z0-9]+-[a-zA-Z0-9-]+\.trycloudflare\.com")
        for line in self.proc.stdout:
            m = url_re.search(line)
            if m and not self.public_url:
                cand = m.group(0)
                if cand.lower().startswith("https://api."):
                    continue
                self.public_url = cand
                logger.info("Public HTTPS Tunnel active: %s", self.public_url)
                try:
                    database.update_settings({"public_url": self.public_url})
                except Exception:
                    pass
        self.running = False

    def stop_unlocked(self) -> None:
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
        self.running = False
        self.public_url = ""

    def start_watchdog(self, port: int = 8000, on_url_change=None) -> None:
        """
        Self-healing background watchdog:
        - Detects if cloudflared died OR Windows woke from Sleep with a stale tunnel.
        - Automatically restarts cloudflared (--protocol http2) and notifies Telegram Bot
          so 4G/5G Mobile & Telegram Menu Button ALWAYS stay online without touching Antigravity!
        """
        self._on_url_change = on_url_change
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            return
        self._watchdog_stop.clear()

        def _loop() -> None:
            import urllib.request
            consecutive_fails = 0
            while not self._watchdog_stop.wait(45.0):
                if not find_cloudflared():
                    continue
                cur_url = self.public_url
                proc_dead = (self.proc is None) or (self.proc.poll() is not None) or (not self.running) or (not cur_url)
                healthy = False
                if not proc_dead and cur_url:
                    try:
                        with urllib.request.urlopen(f"{cur_url}/api/ping", timeout=8.0) as resp:
                            healthy = (resp.status == 200)
                    except Exception:
                        healthy = False

                if healthy:
                    consecutive_fails = 0
                    continue

                consecutive_fails += 1
                if proc_dead or consecutive_fails >= 2:
                    logger.warning("Public HTTPS tunnel lost/stale (fails=%d) — auto-reconnecting...", consecutive_fails)
                    consecutive_fails = 0
                    try:
                        with self._lock:
                            self.stop_unlocked()
                        st = self.start(port)
                        new_url = str(st.get("public_url") or "")
                        if new_url and new_url != cur_url and self._on_url_change:
                            try:
                                self._on_url_change(new_url)
                            except Exception:
                                pass
                    except Exception as exc:
                        logger.warning("Tunnel watchdog reconnect error: %s", exc)

        self._watchdog_thread = threading.Thread(target=_loop, daemon=True, name="tunnel-watchdog")
        self._watchdog_thread.start()

    def stop(self) -> None:
        self._watchdog_stop.set()
        with self._lock:
            self.stop_unlocked()

    def status(self, port: int = 8000) -> Dict[str, object]:
        lan_ip = get_lan_ip()
        return {
            "running": self.running and bool(self.public_url),
            "public_url": self.public_url,
            "local_url": f"http://127.0.0.1:{port}",
            "lan_url": f"http://{lan_ip}:{port}",
            "cloudflared_available": bool(find_cloudflared()),
            "last_error": self.last_error,
        }


tunnel_manager = TunnelManager()

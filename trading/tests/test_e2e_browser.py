"""Browser end-to-end test: boots `jarvis serve` on live market data and drives the real UI with Playwright.
Opt-in with the live suite (``pytest -m live``); needs Node, the `playwright` Node package and a built UI."""
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.live
WEB = Path(__file__).resolve().parent.parent / "web"
PW = "correct-horse-battery-9"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_browser_workflows(tmp_path):
    if not shutil.which("node"):
        pytest.skip("node not installed")
    if not (WEB / "dist" / "index.html").exists():
        pytest.skip("UI not built (cd web && npm run build)")
    if subprocess.run(["node", "-e", "require('playwright')"], capture_output=True).returncode != 0:
        pytest.skip("Node playwright package not available")
    port = free_port()
    env = {**os.environ, "JARVIS_DATA_DIR": str(tmp_path / "data"), "JARVIS_ADMIN_USERNAME": "owner",
           "JARVIS_ADMIN_PASSWORD": PW, "JARVIS_PORT": str(port), "JARVIS_ENV": "development",
           "JARVIS_WEB_DIST": str(WEB / "dist")}
    proc = subprocess.Popen([sys.executable, "-m", "jarvis", "serve"], env=env, cwd=tmp_path,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                if httpx.get(base + "/api/health", timeout=2).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            time.sleep(0.5)
        time.sleep(6)          # let the first live quotes arrive
        r = subprocess.run(["node", str(WEB / "e2e" / "run-e2e.cjs"), base, "owner", PW], capture_output=True,
                           text=True, timeout=400)
        assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()

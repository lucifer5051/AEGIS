"""SAGE launcher — one entry point that starts the whole workstation.

Checks the environment, starts Ollama when it is installed but idle (and only
stops it again if this launcher started it), opens the loopback API on a free
port, waits until it answers, then opens the browser. Every step writes to
``%LOCALAPPDATA%/SAGE/logs``.

Usage:
    python -m src.launcher [--port N] [--no-browser] [--no-ollama]
                           [--allow-model-pull] [--model NAME]
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

LOG = logging.getLogger("sage.launcher")

OLLAMA_URL = os.environ.get("SAGE_OLLAMA_HOST", "http://127.0.0.1:11434")
DEFAULT_MODEL = "qwen3.5:4b"
TOKEN_HEADER = "X-SAGE-Token"
CREATE_NO_WINDOW = 0x08000000


# ---------------------------------------------------------------- locations


def _project_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parents[1]


def _state_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    path = Path(base) / "SAGE"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _log_dir() -> Path:
    path = _state_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _lock_path() -> Path:
    return _state_dir() / "sage.lock"


# ------------------------------------------------------------------- logging


def _configure_logging(verbose: bool) -> None:
    stamp = _dt.datetime.now().strftime("%Y%m%d")
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    file_handler = logging.FileHandler(_log_dir() / f"sage-{stamp}.log", encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)


def _fatal(message: str, detail: str = "") -> None:
    LOG.error("%s %s", message, detail)
    text = f"{message}\n\n{detail}" if detail else message
    text += f"\n\nLogs: {_log_dir()}"
    if sys.stderr is not None:
        print(text, file=sys.stderr)
    else:  # pragma: no cover - packaged windowed build
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, "SAGE could not start", 0x10)
        except Exception:
            pass


# -------------------------------------------------------------- small helpers


def _pick_port(preferred: int = 0) -> int:
    """Return a free loopback port; fall back to any free port if `preferred` is taken."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", preferred))
        except OSError:
            if preferred == 0:
                raise
            LOG.warning("Port %s is in use by another program; using a free port instead", preferred)
            sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    import ctypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _http_json(url: str, token: Optional[str] = None, timeout: float = 2.0) -> Optional[Any]:
    request = urllib.request.Request(url)
    if token:
        request.add_header(TOKEN_HEADER, token)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                return None
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _health(port: int, token: str) -> bool:
    return _http_json(f"http://127.0.0.1:{port}/api/status", token, timeout=1.5) is not None


def _wait_until(predicate, timeout: float, interval: float = 0.25) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


# --------------------------------------------------------------------- lock


def _read_lock() -> Optional[dict]:
    try:
        return json.loads(_lock_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _lock_payload(port: int, token: str, control_port: int) -> dict:
    return {"pid": os.getpid(), "port": port, "token": token, "control_port": control_port}


def _write_lock(port: int, token: str, control_port: int) -> None:
    payload = _lock_payload(port, token, control_port)
    try:
        _lock_path().write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        LOG.warning("Could not write the single-instance lock file")


def _claim_lock(port: int, token: str, control_port: int) -> bool:
    """Create the lock exclusively so two launchers can never both start."""
    payload = json.dumps(_lock_payload(port, token, control_port))
    try:
        fd = os.open(str(_lock_path()), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    except OSError:
        LOG.warning("Could not claim the single-instance lock file")
        return True
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(payload)
    return True


def _clear_lock(pid: Optional[int] = None, token: Optional[str] = None) -> None:
    """Remove the lock, but only while it still belongs to `pid`/`token`."""
    if pid is not None:
        lock = _read_lock() or {}
        if lock.get("pid") != pid or (token is not None and lock.get("token") != token):
            return
    try:
        _lock_path().unlink()
    except OSError:
        pass


def _existing_instance(wait: float = 0.0) -> Optional[dict]:
    lock = _read_lock()
    if not lock:
        return None
    pid, port, token = lock.get("pid"), lock.get("port"), lock.get("token")
    if not (isinstance(pid, int) and isinstance(port, int) and isinstance(token, str)):
        return None
    if not _pid_alive(pid):
        return None
    if _health(port, token):
        return lock
    if wait > 0 and _wait_until(lambda: _health(port, token), timeout=wait):
        return lock
    return None


def _start_control(server, control_port: int) -> socket.socket:
    """Loopback-only control socket so a windowed build can be stopped cleanly."""
    control = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    control.bind(("127.0.0.1", control_port))
    control.listen(2)

    def loop() -> None:
        while True:
            try:
                conn, _ = control.accept()
            except OSError:
                return
            with conn:
                try:
                    command = conn.recv(64).decode("ascii", "ignore").strip()
                except OSError:
                    continue
                if command == "stop":
                    LOG.info("Stop requested on the launcher control port")
                    server.should_exit = True
                    return

    threading.Thread(target=loop, name="sage-control", daemon=True).start()
    return control


def _request_stop() -> int:
    lock = _read_lock()
    if not lock:
        print("SAGE is not running.")
        return 0
    control_port = lock.get("control_port")
    pid = lock.get("pid")
    if not isinstance(control_port, int) or not isinstance(pid, int) or not _pid_alive(pid):
        print("SAGE is not running.")
        _clear_lock()
        return 0
    try:
        with socket.create_connection(("127.0.0.1", control_port), timeout=3.0) as conn:
            conn.sendall(b"stop\n")
    except OSError as exc:
        print(f"SAGE did not accept the stop request: {exc}")
        return 1
    if _wait_until(lambda: not _pid_alive(pid), timeout=20.0):
        print("SAGE stopped.")
        return 0
    print("SAGE was asked to stop but is still running; see the logs.")
    return 1


# ------------------------------------------------------------------- ollama


def _ollama_binary() -> Optional[str]:
    found = shutil.which("ollama")
    if found:
        return found
    candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    return str(candidate) if candidate.is_file() else None


def _ollama_tags() -> Optional[list]:
    payload = _http_json(f"{OLLAMA_URL}/api/tags", timeout=2.0)
    if not isinstance(payload, dict):
        return None
    models = payload.get("models")
    return models if isinstance(models, list) else []


def _start_ollama(binary: str) -> Optional[subprocess.Popen]:
    log_file = open(_log_dir() / "ollama.log", "a", encoding="utf-8")
    flags = CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        process = subprocess.Popen(
            [binary, "serve"],
            stdout=log_file,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
        )
    except OSError as exc:
        LOG.warning("Could not start Ollama: %s", exc)
        log_file.close()
        return None
    LOG.info("Started Ollama (pid %s)", process.pid)
    return process


def _ask_to_pull(model: str) -> bool:
    message = (
        f"The local model {model} is not installed.\n\n"
        "SAGE needs it for conversation and task reasoning. Downloading it can take "
        "several gigabytes and a while on a slow connection.\n\n"
        "Download it now?\n\n(You can also run: ollama pull " + model + ")"
    )
    if sys.stderr is not None:
        print(message, file=sys.stderr)
        try:
            answer = input("Download now? [y/N] ").strip().lower()
        except EOFError:
            return False
        return answer in {"y", "yes"}
    try:  # pragma: no cover - packaged windowed build
        import ctypes

        MB_YESNO, MB_ICONQUESTION = 0x04, 0x20
        return ctypes.windll.user32.MessageBoxW(None, message, "SAGE — model missing", MB_YESNO | MB_ICONQUESTION) == 6
    except Exception:
        return False


def _pull_model(binary: str, model: str) -> bool:
    LOG.info("Pulling model %s", model)
    try:
        result = subprocess.run([binary, "pull", model], check=False)
    except OSError as exc:
        LOG.warning("ollama pull failed: %s", exc)
        return False
    return result.returncode == 0


# --------------------------------------------------------------------- main


def _open_sage_ui(url: str) -> None:
    from src.desktop.browser_resolver import BrowserUnavailableError, launch_in_neo

    try:
        launch_in_neo(url)
    except BrowserUnavailableError as exc:
        LOG.warning("%s", exc)
        if sys.stderr is not None:
            print(str(exc))


def run(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="sage", description="Start the SAGE workstation.")
    parser.add_argument("--port", type=int, default=0, help="Loopback port (default: any free port)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser window")
    parser.add_argument("--no-ollama", action="store_true", help="Do not start or wait for Ollama")
    parser.add_argument("--allow-model-pull", action="store_true", help="Download a missing model without asking")
    parser.add_argument("--model", default=os.environ.get("SAGE_MODEL", DEFAULT_MODEL))
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--stop", action="store_true", help="Stop a running SAGE instance and exit")
    args = parser.parse_args(argv)

    _configure_logging(args.verbose)
    LOG.info("SAGE launcher starting (frozen=%s)", bool(getattr(sys, "frozen", False)))

    if args.stop:
        return _request_stop()

    if getattr(sys, "frozen", False):
        os.environ.setdefault("SAGE_WEB_DIST", str(_project_root() / "web" / "dist"))

    existing = _existing_instance()
    if existing:
        url = f"http://127.0.0.1:{existing['port']}/?token={existing['token']}"
        LOG.info("SAGE is already running on port %s — opening it", existing["port"])
        if not args.no_browser:
            _open_sage_ui(url)
        return 0

    port = _pick_port(args.port)
    token = secrets.token_urlsafe(32)
    control_port = _pick_port()

    if not _claim_lock(port, token, control_port):
        existing = _existing_instance(wait=40.0)
        if existing:
            url = f"http://127.0.0.1:{existing['port']}/?token={existing['token']}"
            LOG.info("SAGE is already running on port %s — opening it", existing["port"])
            if not args.no_browser:
                _open_sage_ui(url)
            return 0
        LOG.warning("Replacing a lock left behind by an instance that is not answering")
        _clear_lock()
        if not _claim_lock(port, token, control_port):
            _fatal("Another SAGE instance is starting.", "Try again in a few seconds.")
            return 1

    ollama_process: Optional[subprocess.Popen] = None
    app: Optional[Any] = None
    server: Optional[Any] = None
    control: Optional[Any] = None
    try:
        ollama_binary = _ollama_binary()
        if not args.no_ollama:
            models = _ollama_tags()
            if models is None:
                if ollama_binary is None:
                    LOG.warning("Ollama is not installed; SAGE will run without a local model")
                else:
                    ollama_process = _start_ollama(ollama_binary)
                    if ollama_process and _wait_until(lambda: _ollama_tags() is not None, timeout=25.0):
                        models = _ollama_tags() or []
                    else:
                        LOG.warning("Ollama did not answer on %s", OLLAMA_URL)
            if models is not None and ollama_binary:
                installed = {str(m.get("name", "")).split(":")[0] for m in models if isinstance(m, dict)}
                installed |= {str(m.get("name", "")) for m in models if isinstance(m, dict)}
                model_name = args.model
                if model_name not in installed and model_name.split(":")[0] not in installed:
                    LOG.warning("Model %s is not installed", model_name)
                    if args.allow_model_pull or _ask_to_pull(model_name):
                        if not _pull_model(ollama_binary, model_name):
                            LOG.warning(
                                "Model %s is still unavailable; conversation will fail until it is installed",
                                model_name,
                            )
                    else:
                        LOG.info("Model download declined; starting without it")

        try:
            from src.runtime import SageApplication  # noqa: WPS433 - heavy import, needs logging first
        except Exception as exc:
            _fatal("Could not import the SAGE runtime.", str(exc))
            return 1

        try:
            app = SageApplication()
            app.start()
        except Exception as exc:
            _fatal("SAGE failed to start its runtime.", str(exc))
            return 1

        try:
            import uvicorn

            from src.ui.server import create_app

            fastapi_app = create_app(app, session_token=token)
            server = uvicorn.Server(
                uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="warning", log_config=None)
            )
            uvicorn_thread = threading.Thread(target=server.run, name="sage-uvicorn", daemon=True)
            uvicorn_thread.start()
        except Exception as exc:
            _fatal("SAGE could not open its local API.", str(exc))
            return 1

        if not _wait_until(lambda: _health(port, token), timeout=45.0):
            _fatal("The SAGE API did not become healthy.", f"Checked http://127.0.0.1:{port}/api/status")
            return 1

        control = _start_control(server, control_port)
        url = f"http://127.0.0.1:{port}/?token={token}"
        LOG.info("SAGE is ready on port %s", port)
        if not args.no_browser:
            threading.Timer(0.4, _open_sage_ui, args=(url,)).start()
        if sys.stderr is not None:
            print(f"SAGE is running at http://127.0.0.1:{port}/  (Ctrl+C or 'SAGE.exe --stop' to stop)")

        try:
            uvicorn_thread.join()
        except KeyboardInterrupt:
            LOG.info("Stopping SAGE")
            server.should_exit = True
            uvicorn_thread.join(timeout=10.0)
    finally:
        _clear_lock(os.getpid(), token)
        if control is not None:
            control.close()
        if server is not None:
            server.should_exit = True
        if app is not None:
            try:
                app.stop()
            except Exception:
                LOG.debug("Runtime shutdown raised", exc_info=True)
        if ollama_process is not None and ollama_process.poll() is None:
            LOG.info("Stopping the Ollama process this launcher started")
            ollama_process.terminate()
            try:
                ollama_process.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                ollama_process.kill()
    return 0


def main() -> None:
    try:
        code = run()
    except Exception as exc:  # pragma: no cover - last-resort guard
        LOG.exception("Unhandled launcher error")
        _fatal("SAGE stopped unexpectedly.", str(exc))
        code = 1
    raise SystemExit(code)


if __name__ == "__main__":
    main()

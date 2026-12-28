"""Background read-only high-resolution CDR preview service using CorelDRAW 2022.

Strictly enforces PLAN.md CorelDRAW safety rules:
- Compiled locally into `%LOCALAPPDATA%\\Labelit\\bin\\corel_worker.exe` (out of Git).
- Never attaches to, alters, or closes a pre-existing CorelDRAW session.
- Records exact spawned `corel_pid` and kills ONLY that PID on timeout/cancel (verified `CorelDRW.exe`).
- Caches rendered PNGs in local `cache/previews/`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import sys
import threading
from pathlib import Path

_logger = logging.getLogger(__name__)

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

CSC_PATH = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
VGCORE_DLL = Path(
    r"C:\Program Files\Corel\CorelDRAW Graphics Suite 2022\Programs64\Assemblies\Corel.Interop.VGCore.dll"
)
WORKER_CS = Path(__file__).resolve().parents[1] / "corel_worker" / "CorelPreviewWorker.cs"
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _cache_png_path(preview_cache_dir: Path, cdr_path: Path, max_px: int = 1200) -> Path:
    try:
        st = cdr_path.stat()
        raw = f"{cdr_path.resolve()}|{st.st_size}|{st.st_mtime_ns}|{max_px}"
    except OSError:
        raw = f"{cdr_path}|{max_px}"
    digest = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:24]
    return preview_cache_dir / f"cdr_{digest}.png"


def is_corel_running() -> bool:
    """Return True if any CorelDRW.exe process is currently running."""
    if sys.platform != "win32":
        return False
    try:
        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq CorelDRW.exe", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=_CREATE_NO_WINDOW,
        )
        return "coreldrw.exe" in (r.stdout or "").lower()
    except Exception as exc:
        _logger.warning("Could not query running CorelDRW.exe processes: %s", exc)
        return False


def _kill_pid_if_corel(pid: int) -> None:
    """Kill ONLY the recorded PID, and ONLY after confirming its image name is CorelDRW.exe."""
    if sys.platform != "win32" or pid <= 0:
        return
    try:
        chk = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=_CREATE_NO_WINDOW,
        )
        if "coreldrw.exe" in (chk.stdout or "").lower():
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                capture_output=True,
                timeout=5,
                creationflags=_CREATE_NO_WINDOW,
            )
    except Exception as exc:
        _logger.warning("Failed to terminate spawned CorelDRW PID %s: %s", pid, exc)


def ensure_worker_compiled(bin_dir: Path) -> Path | None:
    """Compile CorelPreviewWorker.cs locally if needed. Returns exe path or None."""
    if sys.platform != "win32" or not CSC_PATH.is_file() or not VGCORE_DLL.is_file() or not WORKER_CS.is_file():
        return None
    bin_dir.mkdir(parents=True, exist_ok=True)
    exe_path = bin_dir / "corel_worker.exe"
    if exe_path.is_file() and exe_path.stat().st_mtime >= WORKER_CS.stat().st_mtime:
        return exe_path
    cmd = [
        str(CSC_PATH),
        "/nologo",
        "/platform:x64",
        "/target:exe",
        f"/out:{exe_path}",
        f"/r:{VGCORE_DLL}",
        "/r:System.Web.Extensions.dll",
        str(WORKER_CS),
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, creationflags=_CREATE_NO_WINDOW)
        if r.returncode == 0 and exe_path.is_file():
            return exe_path
        _logger.warning("corel_worker.exe compile failed (rc=%s): %s", r.returncode, (r.stderr or r.stdout).strip())
    except Exception as exc:
        _logger.warning("corel_worker.exe compile error: %s", exc)
    return None


class _RenderSignals(QObject):
    finished = Signal(str, str, str)  # (cdr_path_str, status, png_path_or_message)


class _RenderTask(QRunnable):
    def __init__(
        self,
        cdr_path: Path,
        out_png: Path,
        bin_dir: Path,
        max_px: int,
        timeout_s: float,
        cancel_event: threading.Event,
        signals: _RenderSignals,
    ):
        super().__init__()
        self.cdr_path = cdr_path
        self.out_png = out_png
        self.bin_dir = bin_dir
        self.max_px = max_px
        self.timeout_s = timeout_s
        self.cancel_event = cancel_event
        self.signals = signals

    def run(self) -> None:
        if self.cancel_event.is_set():
            return
        if self.out_png.is_file():
            self.signals.finished.emit(str(self.cdr_path), "ok", str(self.out_png))
            return
        if is_corel_running():
            self.signals.finished.emit(
                str(self.cdr_path),
                "corel_busy",
                "CorelDRAW is already open — showing embedded thumbnail.",
            )
            return
        exe = ensure_worker_compiled(self.bin_dir)
        if exe is None:
            self.signals.finished.emit(
                str(self.cdr_path),
                "unavailable",
                "CorelDRAW worker could not be compiled.",
            )
            return

        recorded_corel_pid = 0
        final_payload: dict = {}
        try:
            proc = subprocess.Popen(
                [str(exe), str(self.cdr_path), str(self.out_png), str(self.max_px)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=_CREATE_NO_WINDOW,
            )

            def _read_stdout():
                nonlocal recorded_corel_pid, final_payload
                if proc.stdout is None:
                    return
                for line in proc.stdout:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if obj.get("event") == "started" and obj.get("corel_pid"):
                        recorded_corel_pid = int(obj["corel_pid"])
                    if "status" in obj:
                        final_payload = obj

            reader = threading.Thread(target=_read_stdout, daemon=True)
            reader.start()

            deadline_steps = max(1, int(self.timeout_s / 0.2))
            timed_out = True
            for _ in range(deadline_steps):
                if proc.poll() is not None:
                    timed_out = False
                    break
                if self.cancel_event.is_set():
                    break
                threading.Event().wait(0.2)

            if timed_out or self.cancel_event.is_set():
                try:
                    proc.kill()
                except Exception as exc:
                    _logger.warning("Could not kill timed-out corel_worker process: %s", exc)
                if recorded_corel_pid:
                    _kill_pid_if_corel(recorded_corel_pid)
                if not self.cancel_event.is_set():
                    self.signals.finished.emit(str(self.cdr_path), "timeout", "CorelDRAW render timed out.")
                return

            reader.join(timeout=2.0)
            status = str(final_payload.get("status") or "error")
            if status == "ok" and self.out_png.is_file():
                self.signals.finished.emit(str(self.cdr_path), "ok", str(self.out_png))
            else:
                msg = str(final_payload.get("message") or final_payload.get("error_code") or status)
                self.signals.finished.emit(str(self.cdr_path), status, msg)
        except Exception as exc:
            if recorded_corel_pid:
                _kill_pid_if_corel(recorded_corel_pid)
            self.signals.finished.emit(str(self.cdr_path), "error", str(exc))


class CorelPreviewService(QObject):
    """Single-threaded background queue for sharp read-only CDR page-1 previews."""

    preview_ready = Signal(str, str)  # (cdr_path_str, cached_png_path)
    preview_status = Signal(str, str, str)  # (cdr_path_str, status, message)

    def __init__(self, preview_cache_dir: Path, bin_dir: Path, parent: QObject | None = None):
        super().__init__(parent)
        self.preview_cache_dir = Path(preview_cache_dir)
        self.preview_cache_dir.mkdir(parents=True, exist_ok=True)
        self.bin_dir = Path(bin_dir)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)  # Never run 2 CorelDRAW instances simultaneously
        self._cancel_event: threading.Event | None = None
        self._signals = _RenderSignals(self)
        self._signals.finished.connect(self._on_finished)

    def get_cached_preview(self, cdr_path: Path, max_px: int = 1200) -> Path | None:
        p = _cache_png_path(self.preview_cache_dir, cdr_path, max_px=max_px)
        return p if p.is_file() else None

    def request_preview(self, cdr_path: Path, max_px: int = 1200, timeout_s: float = 45.0) -> Path | None:
        """Return cached sharp preview immediately if present, else queue background render."""
        if not cdr_path.is_file() or cdr_path.suffix.lower() != ".cdr":
            return None
        cached = self.get_cached_preview(cdr_path, max_px=max_px)
        if cached is not None:
            return cached
        # Cancel any previous unstarted/running preview request for snappy UX
        if self._cancel_event is not None:
            self._cancel_event.set()
        self._cancel_event = threading.Event()
        out_png = _cache_png_path(self.preview_cache_dir, cdr_path, max_px=max_px)
        self._pool.clear()
        self.preview_status.emit(str(cdr_path), "rendering", "Rendering sharp preview via CorelDRAW…")
        task = _RenderTask(
            cdr_path, out_png, self.bin_dir, max_px, timeout_s, self._cancel_event, self._signals
        )
        self._pool.start(task)
        return None

    def cancel_active(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
        self._pool.clear()

    def _on_finished(self, cdr_path_str: str, status: str, payload: str) -> None:
        if status == "ok":
            self.preview_ready.emit(cdr_path_str, payload)
            self.preview_status.emit(cdr_path_str, "ok", "Sharp CorelDRAW preview cached")
        else:
            self.preview_status.emit(cdr_path_str, status, payload)

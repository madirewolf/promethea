"""Process entry point: wires the engine, search, RSS and the API server together and
runs them either headless or behind the desktop window."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import logging
import logging.handlers
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import IO, Any, Callable

import aiohttp

from . import APP_NAME, __version__
from .engine import AddOptions, DuplicateTorrent, Engine, SourceError
from .paths import data_dir
from .prefs import Prefs
from .rss import RssManager
from .search import SearchManager
from .server import Desktop, Hub, Server
from .util import atomic_write_json, error_text, read_json

log = logging.getLogger("promethea.app")


class Core:
    """Everything except the GUI. All methods run on one asyncio loop."""

    def __init__(self, home: Path, desktop: Desktop | None = None,
                 on_quit: Callable[[], None] | None = None) -> None:
        self.home = home
        self.prefs = Prefs(home / "prefs.json")
        self.hub = Hub()
        self.engine = Engine(home, self.prefs, self.hub.emit)
        self.search = SearchManager(home / "search", self.hub.emit)
        self.rss = RssManager(home / "rss", self.hub.emit, self._add_from_rss, lambda: {"rss": self.prefs["rss"]})
        self.server = Server(engine=self.engine, prefs=self.prefs, hub=self.hub, data_dir=home,
                             rss=self.rss, search=self.search, desktop=desktop, on_quit=on_quit)

    async def _add_from_rss(self, url: str, params: dict[str, Any]) -> None:
        # Named by its title: tracker links carry passkeys, which don't belong in the log.
        what = f"“{params.get('article') or 'an article'}” (rule “{params.get('rule') or ''}”)"
        try:
            await self.engine.add_text(url, AddOptions.from_dict(params))
        except DuplicateTorrent as e:
            log.info("RSS: %s: %s", what, e)  # its trackers were merged in, as qBittorrent does
        except (SourceError, aiohttp.ClientError, OSError) as e:
            self.engine._log("warning", f"RSS: couldn't download {what}: {error_text(e)}")

    async def start(self, port: int = 0, *, fallback: bool = False) -> int:
        await self.engine.open()
        await self.search.start()
        await self.rss.start()
        port = await self.server.start_local(port, fallback=fallback)
        await self.server.apply_webui()
        return port

    async def close(self) -> None:
        for name, step in (("server", self.server.close), ("rss", self.rss.close),
                           ("search", self.search.close), ("engine", self.engine.close)):
            try:
                await step()
            except Exception:  # noqa: BLE001
                log.exception("shutting down %s failed", name)


class Instance:
    """Single-instance guard: a lock file (and on Windows a named mutex), plus instance.json
    with the local API port and token so a second launch (double-clicked .torrent, magnet link)
    can hand its sources over."""

    KEEP_EVERY = 2.0  # seconds between checks that instance.json is still in place

    def __init__(self, home: Path) -> None:
        self.lock_path = home / "instance.lock"
        self.info_path = home / "instance.json"
        self._fh: IO[bytes] | None = None
        self._mutex: int | None = None
        self._info: dict[str, Any] | None = None
        self._guard = threading.Lock()
        self._stop = threading.Event()
        self._keeper: threading.Thread | None = None

    def claim(self, sources: list[str], timeout: float = 30.0) -> bool | None:
        """Own the profile, or give `sources` to the copy that does (and bring its window up).
        None when this process owns it now, True when the running copy took them, False when
        there is one but it never answered."""
        deadline = time.monotonic() + timeout
        while True:
            # The running copy is asked first: an answer from it says more than a free lock.
            info = self._published()
            if info is not None and self._hand_over(info, sources):
                return True
            # Nobody answered: it's still starting or is quitting (the lock says so), or it's gone.
            if self.acquire():
                return None
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.25)

    def acquire(self) -> bool:
        if not self._lock_file():
            return False
        if sys.platform == "win32" and not self._take_mutex():
            self._unlock_file()
            return False
        return True

    def publish(self, port: int, token: str) -> None:
        with self._guard:
            self._info = {"pid": os.getpid(), "port": port, "token": token}
            atomic_write_json(self.info_path, self._info)
            if self._keeper is None:
                self._keeper = threading.Thread(target=self._keep, name="promethea-instance", daemon=True)
                self._keeper.start()

    def withdraw(self) -> None:
        """Stop taking hand-overs: a second launch now waits for this copy to finish. Only this
        copy's instance.json is removed, never one another copy has published since."""
        with self._guard:
            self._info = None
            self._stop.set()
            current = read_json(self.info_path, None)
            if isinstance(current, dict) and current.get("pid") == os.getpid():
                with contextlib.suppress(OSError):
                    self.info_path.unlink()

    def release(self) -> None:
        self.withdraw()
        self._unlock_file()
        if self._mutex is not None:
            import ctypes

            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._mutex))
            self._mutex = None

    # ------------------------------------------------------------- the lock
    def _lock_file(self) -> bool:
        fh = open(self.lock_path, "a+b")  # noqa: SIM115 - held for the process lifetime
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._fh = fh
        return True

    def _unlock_file(self) -> None:
        if self._fh is not None:
            with contextlib.suppress(OSError, ValueError):
                if sys.platform == "win32":
                    import msvcrt

                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                self._fh.close()
            self._fh = None

    def _take_mutex(self) -> bool:
        """A named mutex that exists for as long as this process holds it. The lock file alone
        isn't enough on Windows: a copy started from a packaged (MSIX) app can be given that
        app's private, redirected AppData, where instance.lock is a different file."""
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        profile = os.path.normcase(str(self.lock_path.resolve()))
        name = "Local\\Promethea-" + hashlib.sha256(profile.encode()).hexdigest()[:32]
        handle = kernel32.CreateMutexW(None, False, name)
        error = ctypes.get_last_error()
        if not handle:
            log.warning("couldn't create the instance mutex (error %d); the lock file alone guards this profile", error)
            return True
        if error == 183:  # ERROR_ALREADY_EXISTS: another copy has it
            kernel32.CloseHandle(handle)
            return False
        self._mutex = handle
        return True

    # ------------------------------------------------------------- instance.json
    def _published(self) -> dict[str, Any] | None:
        """What a running copy published, or None when there's nothing usable: no file, or one
        left behind by a copy that is gone."""
        info = read_json(self.info_path, None)
        if not isinstance(info, dict) or not info.get("port") or not info.get("token"):
            return None
        pid = info.get("pid")
        if isinstance(pid, int) and (pid == os.getpid() or not _alive(pid)):
            return None
        return info

    def _hand_over(self, info: dict[str, Any], sources: list[str]) -> bool:
        _allow_foreground(info.get("pid"))
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{int(info['port'])}/api/app/open",
                data=json.dumps({"sources": sources}).encode(),
                method="POST",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {info['token']}"},
            )
            with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - fixed loopback URL
                return r.status == 200
        except (OSError, urllib.error.URLError, ValueError, TypeError):
            return False

    def _keep(self) -> None:
        """Every hand-over goes through instance.json, so it isn't left to chance: this puts it
        back if it goes missing or is left over from a copy that is gone."""
        while not self._stop.wait(self.KEEP_EVERY):
            with self._guard:
                if self._info is None:
                    return
                try:
                    self._mend()
                except Exception:  # noqa: BLE001 - try again next round
                    log.exception("checking instance.json failed")

    def _mend(self) -> None:
        current = read_json(self.info_path, None)
        if current != self._info:
            theirs = isinstance(current, dict) and current.get("pid") != os.getpid() and _alive(current.get("pid"))
            if not theirs:
                log.warning("instance.json was %s; writing it again", "missing" if current is None else "out of date")
                atomic_write_json(self.info_path, self._info)


def _alive(pid: Any) -> bool:
    """Whether a process with this id is running."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it's there, under another account
        try:
            code = wintypes.DWORD()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _allow_foreground(pid: Any) -> None:
    """Let the running instance bring its window to the front: Windows only lets the process
    the user is interacting with do that, and this one can pass the right on."""
    if sys.platform == "win32" and isinstance(pid, int):
        with contextlib.suppress(Exception):
            import ctypes

            ctypes.windll.user32.AllowSetForegroundWindow(pid)


def setup_logging(home: Path, *, console: bool) -> None:
    logs = home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(logs / "promethea.log", maxBytes=2 * 1024 * 1024, backupCount=3,
                                              encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if console:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


async def run_headless(home: Path, port: int, sources: list[str], instance: Instance) -> None:
    stop = asyncio.Event()
    core = Core(home, on_quit=stop.set)
    port = await core.start(port)
    instance.publish(port, core.server.token)
    print(f"{APP_NAME} {__version__} is running. Open {core.server.local_url()}", flush=True)
    if sources:
        await core.server.open_sources(sources)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, stop.set)
    try:
        await stop.wait()
    finally:
        await core.close()


def _complain(text: str) -> None:
    """Tell whoever launched Promethea: on the console, or in a message box when there's none
    (pythonw.exe, opening a .torrent file)."""
    if sys.stderr is not None:
        print(text, file=sys.stderr)
    elif sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10)  # MB_ICONERROR


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="promethea", description=f"{APP_NAME}: a fast BitTorrent client.")
    p.add_argument("sources", nargs="*", help=".torrent files, magnet links or info hashes to add")
    p.add_argument("--headless", action="store_true", help="run without a window (use the Web UI)")
    p.add_argument("--port", type=int, default=0, help="port of the local API (default: the desktop app's last one; headless, random)")
    p.add_argument("--minimized", action="store_true", help="start hidden in the tray")
    p.add_argument("--data-dir", help="settings and state directory (default: per-user app data)")
    p.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.data_dir:
        os.environ["PROMETHEA_HOME"] = str(Path(args.data_dir).resolve())
    home = data_dir()
    sources = [os.path.abspath(s) if os.path.isfile(s) else s for s in args.sources]

    instance = Instance(home)
    handed = instance.claim(sources)
    if handed:
        # Another Promethea owns this profile and took what we were asked to open.
        return 0
    if handed is False:
        _complain(f"{APP_NAME} is already running but isn't responding.")
        return 1

    setup_logging(home, console=args.headless)
    log.info("%s %s starting (data: %s)", APP_NAME, __version__, home)
    try:
        if args.headless:
            with contextlib.suppress(KeyboardInterrupt):
                asyncio.run(run_headless(home, args.port, sources, instance))
        else:
            from .desktop import run_desktop

            run_desktop(home, args, sources, instance)
    finally:
        instance.release()
        log.info("%s stopped", APP_NAME)
    return 0

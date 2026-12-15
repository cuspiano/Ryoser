"""Run the Ryoser shell in a pty and read its screen back through the test VT emulator."""
import codecs, fcntl, os, pty, re, select, signal, struct, subprocess, sys, tempfile, termios, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from vt import VT

ROOT = Path(__file__).resolve().parent.parent


class Session:
    def __init__(self, args=(), rows=24, cols=80, env=None, tmpdir=None):
        self.rows, self.cols = rows, cols
        if tmpdir:
            class _Keep:
                name = tmpdir
                def cleanup(self): pass
            self.tmp = _Keep()
        else:
            self.tmp = tempfile.TemporaryDirectory()
        self.vt = VT(rows, cols)
        self.raw = b""
        e = dict(os.environ, TERM="xterm-256color", RYOSER_HOME=self.tmp.name + "/home",
                 RYOSER_DOWNLOAD_DIR=self.tmp.name + "/dl", HOME=self.tmp.name,
                 RYOSER_CARBONYL=f"{sys.executable} {ROOT}/tests/fake_engine.py")
        e.update(env or {})
        # Do not call forkpty() after test HTTP servers have started threads:
        # forking a multithreaded Python process can deadlock on Python 3.13+.
        # openpty + Popen keeps the child attached to a real PTY while allowing
        # subprocess to use its safer spawn path where available.
        master, slave = pty.openpty()
        os.set_blocking(master, False)
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "ryoser", *args], cwd=ROOT, env=e,
            stdin=slave, stdout=slave, stderr=slave, close_fds=True, start_new_session=True,
        )
        os.close(slave)
        self.pid, self.fd = self.proc.pid, master
        self.started = False
        self._dec = codecs.getincrementaldecoder('utf-8')('replace')
        self._carry = ''
        # Wait for the first actual terminal frame instead of sleeping a fixed
        # interval; startup imports and threaded tests can vary considerably.
        deadline = time.monotonic() + 6.0
        while not self.raw and self.proc.poll() is None and time.monotonic() < deadline:
            self.wait(0.1)

    def wait(self, secs=0.6):
        end = time.time() + secs
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], 0.05)
            if r:
                try:
                    d = os.read(self.fd, 1 << 20)
                except OSError:
                    return
                if not d:
                    return
                self.raw += d
                self._feed(d)

    def _feed(self, d):
        text = self._carry + self._dec.decode(d)
        self._carry = ""
        idx = text.rfind("\x1b")                    # hold back an escape sequence that is still arriving
        if idx != -1 and len(text) - idx < 64 and not re.match(
                r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)|[^\[\]])", text[idx:]):
            self._carry, text = text[idx:], text[:idx]
        text = text.replace("\x1b[?1049h", "").replace("\x1b[?1049l", "")      # the shell's own alt-screen
        self.vt.feed(text)

    def send(self, data, wait=0.5):
        payload = data if isinstance(data, bytes) else data.encode()
        view = memoryview(payload)
        deadline = time.monotonic() + max(2.0, wait + 1.0)
        while view:
            try:
                count = os.write(self.fd, view)
                if count <= 0:
                    raise BrokenPipeError("PTY closed before all input was sent")
                view = view[count:]
            except BlockingIOError:
                # Drain the child output while waiting for room in the PTY's
                # input queue; a blocking master write can deadlock the test
                # runner when a terminal child is repainting heavily.
                self.wait(0.05)
                if time.monotonic() >= deadline:
                    raise TimeoutError("PTY input queue stayed full")
            except OSError:
                return
        self.wait(wait)

    def screen(self):
        return self.vt.lines()

    def show(self):
        for i, l in enumerate(self.screen()):
            print(f"{i:2d}|{l}")

    def alive(self):
        return self.proc.poll() is None

    def close(self):
        try:
            if self.proc.poll() is None:
                # Quit through the application first. Its finally block closes
                # embedded browser engines and SQLite cleanly; killing only the
                # outer PTY process would otherwise orphan engine children that
                # intentionally run in their own session.
                try:
                    os.write(self.fd, b"\x1bq")
                    self.proc.wait(timeout=1.2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                if self.proc.poll() is None:
                    try:
                        os.killpg(self.proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        self.proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(self.proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        self.proc.wait(timeout=1.0)
        except OSError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.tmp.cleanup()

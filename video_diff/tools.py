"""Find and run ffmpeg."""
import atexit
import contextlib
import errno
import functools
import os
import shutil
import signal
import subprocess
import sys
import threading
from concurrent.futures import ALL_COMPLETED, FIRST_EXCEPTION, ThreadPoolExecutor, wait

TIMEOUT_SECONDS = 600
LONGEST_TIMEOUT = 4 * 3600  # a damaged file can claim to last for years
LOOK_UP_EVERY = 0.5  # seconds, see results()
INSTALL_FFMPEG = {
    "darwin": "On a Mac with Homebrew: brew install ffmpeg",
    "win32": "On Windows: winget install Gyan.FFmpeg",
    "linux": "On Ubuntu or Debian: sudo apt install ffmpeg",
}
# Only read local files, even if the input is a playlist that points online.
LOCAL_ONLY = ["-protocol_whitelist", "file"]
# The same, plus "pipe", which ffmpeg needs when a filter prints its numbers to stdout.
LOCAL_AND_PIPE = ["-protocol_whitelist", "file,pipe"]
NUMBER = r"([\d.]+(?:e[+-]?\d+)?)"  # ffmpeg writes tiny numbers like 1.5e-05


class CannotCheck(Exception):
    """A video could not be checked at all. This is not the same as a problem in the video."""


class BadFile(CannotCheck):
    """The file itself is the reason: it is missing, damaged or not a video. So not a full disk or a slow computer."""


class Stopped(KeyboardInterrupt):
    """Someone or something asked the program to stop. `number` says how, such as signal.SIGTERM."""

    def __init__(self, number=signal.SIGINT):
        super().__init__(number)
        self.number = int(number)


def find_program(name):
    """The full path of a program, or None. Only looks in the folders on the PATH.

    On Windows, shutil.which() starts with the current folder. Then an ffmpeg.exe in a project from a stranger would run.
    """
    if sys.platform == "win32":
        name += ".exe"
    for folder in os.environ.get("PATH", os.defpath).split(os.pathsep):
        path = shutil.which(os.path.join(folder, name)) if os.path.isabs(folder) else None
        if path:
            return path
    return None


@functools.lru_cache(maxsize=None)
def find_tools():
    """Return the full paths of ffmpeg and ffprobe."""
    paths = {name: find_program(name) for name in ("ffmpeg", "ffprobe")}
    missing = [name for name, path in paths.items() if not path]
    if missing:
        command = INSTALL_FFMPEG.get(sys.platform)
        raise CannotCheck(f"{' and '.join(missing)} not found. Install ffmpeg, then run this again. "
                          f"{f'{command}. ' if command else ''}Other ways: https://ffmpeg.org/download.html")
    return {name: os.path.abspath(path) for name, path in paths.items()}


# Every ffmpeg that is running now. Only used to stop them all at once, never to pass results around.
_running, _lock, _stopping = set(), threading.Lock(), threading.Event()


def stop_all():
    """Stop every ffmpeg right away."""
    with _lock:
        for process in _running:
            process.kill()


atexit.register(stop_all)  # helpers() has already done this. Only here so that nothing can ever be left running


def run(command, text=True, folder=None, seconds=0):
    """Run ffmpeg or ffprobe. `seconds` is how much video it has to play through, so long ones get longer."""
    if threading.current_thread() is threading.main_thread():
        # The main thread is the one that gets interrupted. That must not happen between starting an ffmpeg and writing
        # down that it runs, or nobody would stop it. So another thread starts it, and this one only waits.
        with helpers(1) as pool:
            return results([pool.submit(_run, command, text, folder, seconds)])[0]
    return _run(command, text, folder, seconds)


def _run(command, text, folder, seconds):
    name, *words = command
    limit = min(max(TIMEOUT_SECONDS, round(seconds)), LONGEST_TIMEOUT)
    with _lock:
        if _stopping.is_set():
            raise CannotCheck("stopped")
        process = subprocess.Popen([find_tools()[name], *words], cwd=folder, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=text,
                                   encoding="utf-8" if text else None, errors="replace" if text else None)
        _running.add(process)
    with process:
        try:
            output, errors = process.communicate(timeout=limit)
        except subprocess.TimeoutExpired:
            process.kill()
            raise CannotCheck(f"{name} took longer than {limit} seconds")
        except BaseException:
            process.kill()
            raise
        finally:
            with _lock:
                _running.discard(process)
    return subprocess.CompletedProcess(command, process.returncode, output, errors)


@contextlib.contextmanager
def helpers(count):
    """Threads for running ffmpeg several times at once. Only for the main thread, which is the one that gets interrupted.

    Leaving early, because of Ctrl-C or an error, stops every ffmpeg right away instead of waiting for it to finish.
    """
    pool = ThreadPoolExecutor(count)
    try:
        yield pool
    except BaseException:
        _stopping.set()  # first, so no new one can slip through
        stop_all()
        raise
    finally:
        pool.shutdown()
        _stopping.clear()


def results(jobs, hurry=True):
    """Wait for these jobs from helpers(), and return their results in this order. Always use this, never job.result().

    Only the main thread can act on Ctrl-C and the like. But if several signals come in at once, Linux can give them to
    another thread, and nothing wakes the main one up. It would sleep until every ffmpeg is done. So it looks up now and then.

    `hurry` stops as soon as one job fails. Without it, the first one in the list that fails is the one you hear about.
    """
    waiting = jobs
    while waiting:
        done, waiting = wait(waiting, LOOK_UP_EVERY, FIRST_EXCEPTION if hurry else ALL_COMPLETED)
        if hurry:
            for job in done:
                job.result()
    return [job.result() for job in jobs]


@contextlib.contextmanager
def stop_cleanly():
    """Treat being told to stop like Ctrl-C: every ffmpeg is stopped, and no temporary file is left behind.

    Without this, Python ends at once on SIGTERM (what most time limits send, also those of coding agents) and on SIGHUP
    (the terminal was closed), while ffmpeg goes on in the background. SIGKILL can't be caught by any program.
    """
    usual = {"SIGINT": signal.default_int_handler, "SIGTERM": signal.SIG_DFL, "SIGHUP": signal.SIG_DFL}  # Windows has no SIGHUP
    before = {}
    if threading.current_thread() is threading.main_thread():
        numbers = {getattr(signal, name): way for name, way in usual.items() if hasattr(signal, name)}
        before = {number: way for number, way in numbers.items() if signal.getsignal(number) == way}  # leave nohup's alone

    def stop(number, frame):
        for each in before:  # more of them must not interrupt the cleaning up
            signal.signal(each, lambda *_: None)  # not SIG_IGN, or Python prints an error about one that just came in
        raise Stopped(number)

    try:
        for number in before:
            signal.signal(number, stop)
        yield
    finally:
        for number, way in before.items():
            signal.signal(number, way)


def say(text, stream=None, end="\n"):
    """Print something. If the program reading it has stopped, as `head` does, drop the rest quietly."""
    stream = stream or sys.stdout
    try:
        print(text, file=stream, end=end, flush=True)
    except OSError as problem:
        if not isinstance(problem, BrokenPipeError) and problem.errno != errno.EINVAL:  # EINVAL is what Windows says
            raise
        # Python tries again when it exits, so give it somewhere to write to.
        nowhere = os.open(os.devnull, os.O_WRONLY)
        os.dup2(nowhere, stream.fileno())
        os.close(nowhere)

"""Find and run ffmpeg."""
import contextlib
import errno
import functools
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

TIMEOUT_SECONDS = 600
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


@functools.lru_cache(maxsize=None)
def find_tools():
    """Return the full paths of ffmpeg and ffprobe."""
    paths = {name: shutil.which(name) for name in ("ffmpeg", "ffprobe")}
    missing = [name for name, path in paths.items() if not path]
    if missing:
        command = INSTALL_FFMPEG.get(sys.platform)
        raise CannotCheck(f"{' and '.join(missing)} not found. Install ffmpeg, then run this again. "
                          f"{f'{command}. ' if command else ''}Other ways: https://ffmpeg.org/download.html")
    return {name: os.path.abspath(path) for name, path in paths.items()}


# Every ffmpeg that is running now. Only used to stop them all at once, never to pass results around.
_running, _lock, _stopping = set(), threading.Lock(), threading.Event()


def run(command, text=True, folder=None, seconds=0):
    """Run ffmpeg or ffprobe. `seconds` is how much video it has to play through, so long ones get longer."""
    name, *words = command
    limit = max(TIMEOUT_SECONDS, round(seconds))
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
        except BaseException:  # Ctrl-C
            process.kill()
            raise
        finally:
            with _lock:
                _running.discard(process)
    return subprocess.CompletedProcess(command, process.returncode, output, errors)


@contextlib.contextmanager
def helpers(count):
    """Threads for running ffmpeg several times at once. Only for the main thread, which is the one Ctrl-C interrupts.

    Leaving early, because of Ctrl-C or an error, stops every ffmpeg right away instead of waiting for it to finish.
    """
    pool = ThreadPoolExecutor(count)
    try:
        yield pool
    except BaseException:
        with _lock:  # so no new one can slip through
            _stopping.set()
            for process in _running:
                process.kill()
        raise
    finally:
        pool.shutdown()
        _stopping.clear()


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

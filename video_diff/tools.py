"""Find and run ffmpeg."""
import functools
import os
import shutil
import subprocess
import sys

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


def run(command, text=True, folder=None, seconds=0):
    """Run ffmpeg or ffprobe. `seconds` is how much video it has to play through, so long ones get longer."""
    name, *words = command
    limit = max(TIMEOUT_SECONDS, round(seconds))
    try:
        return subprocess.run([find_tools()[name], *words], cwd=folder, stdin=subprocess.DEVNULL, capture_output=True,
                              text=text, encoding="utf-8" if text else None, errors="replace" if text else None,
                              timeout=limit)
    except subprocess.TimeoutExpired:
        raise CannotCheck(f"{name} took longer than {limit} seconds")

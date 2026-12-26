"""Play a video through once, and keep everything the checks and the pictures need from it.

Playing a video from start to end is by far the slowest part, so do it here and nowhere else if you can.
"""
import tempfile
from pathlib import Path

from .tools import LOCAL_ONLY, CannotCheck, run

COPY_UP_TO = 600  # seconds: small copies of longer videos would take a lot of memory, so those are read again instead

# Small copies, two pictures a second, for comparing two videos.
FROM_ZERO = "setpts=PTS-STARTPTS"
GRAY = f"{FROM_ZERO},fps=2,scale=320:-2,format=gray"                       # clear changes
BLOCKS = f"{FROM_ZERO},fps=2,scale=32:32:flags=area,format=yuv444p"        # soft changes over a large area
THUMBS = f"{FROM_ZERO},fps=2,scale=18:32,format=gray,trim=duration={COPY_UP_TO}"  # which moments look least alike
THUMB_SIZE = 18 * 32


def play(video, jobs, seconds=0, at=None):
    """Play `video` once and do every job at the same time. Return (ffmpeg's result, {file name: bytes}).

    A job is (stream, filters, where the pictures go). Each one gets its own copy of every picture, so they can't
    disturb each other, and each gives exactly what it would give on its own. `at` is where to start, in seconds.
    """
    words = [word for stream, filters, to in jobs for word in ("-map", stream, "-vf", filters, *to)]
    try:
        with tempfile.TemporaryDirectory() as folder:
            # Two videos often play at once and share the computer, so allow twice the usual time.
            # The jobs already run next to each other, so more than 2 threads for each only gets in the way.
            result = run(["ffmpeg", "-v", "error", "-nostdin", "-filter_threads", "2", *LOCAL_ONLY,
                          *(["-ss", f"{at:.3f}"] if at is not None else []), "-i", str(video), *words],
                         folder=folder, seconds=2 * seconds)
            return result, {path.name: path.read_bytes() for path in Path(folder).iterdir()}
    except OSError as error:
        raise CannotCheck(f"temporary files cannot be saved ({error.strerror}).")


def black_job(shortest):
    """Note where the picture is black (black.txt), and where it is almost black (almost.txt)."""
    def detect(share, name):
        # Mark every picture, so the last one is in the file too. That is where a black ending stops.
        return (f"blackdetect=d={shortest}:pic_th={share}:pix_th=0.10,"
                f"metadata=add:key=seen:value=1,metadata=print:file={name}")
    # Clear the notes in between, or the second detector's file would hold those of the first one too.
    return "0:V:0", (f"{FROM_ZERO},scale=270:-2,{detect(0.998, 'black.txt')},metadata=delete,"
                     f"{detect(0.98, 'almost.txt')}"), ("-f", "null", "-")


def black_parts(notes, shortest):
    """Read [start, end] for every black part of at least `shortest` seconds from the file black_job() made."""
    found, start, at = [], None, 0.0
    for line in notes.decode().splitlines():
        name, _, value = line.partition("=")
        if line.startswith("frame:"):
            at = float(line.rsplit("pts_time:", 1)[1])
        elif name == "lavfi.black_start":
            start = float(value)
        elif name == "lavfi.black_end" and start is not None:
            found.append([start, float(value)])
            start = None
    if start is not None:  # black until the last picture
        found.append([start, at])
    return [pair for pair in found if round(pair[1] - pair[0], 2) >= shortest]


def copy_jobs(seconds):
    """Save the small copies, so comparing two videos does not have to play them again."""
    jobs = [("0:V:0", THUMBS, ("-f", "rawvideo", "thumbs"))]
    if seconds <= COPY_UP_TO:
        jobs += [("0:V:0", GRAY, ("-c:v", "ffv1", "-f", "nut", "gray")),
                 # Not ffv1 for these: it changes the colours of a video with full range colours a little.
                 ("0:V:0", BLOCKS, ("-c:v", "rawvideo", "-f", "nut", "blocks"))]
    return jobs

"""Measure one video and say what a viewer would notice."""
import re
from concurrent.futures import ThreadPoolExecutor

from . import checker
from .tools import LOCAL_AND_PIPE, LOCAL_ONLY, NUMBER, CannotCheck, run

BLACK_MIN = 0.5      # a black stretch at least this long counts
EDGE_BLACK = 1.0     # black this short at the very start or end is just a fade
NEARLY_STILL = 0.66  # a part was already still if at least this share of it was
STILL_STEP = 0.1     # out of 255, per half second: slower than this and the checker would call 4 seconds frozen too
DARK_EDGES = "there are large dark areas at the edges of the picture"  # what a design with a dark background gets


def find_black(video, seconds):
    """Return two lists of [start, end]: where the picture is black, and where it is almost black.

    "Almost" means something small still shows, such as captions over a picture that did not load, or a title card
    that is meant to look like that.
    """
    def scan(share):  # one run each: how ffmpeg labels two detectors in one run differs between its versions
        result = run(["ffmpeg", "-hide_banner", "-nostats", "-nostdin", *LOCAL_ONLY,
                      "-i", str(video), "-map", "0:V:0", "-vf",
                      f"setpts=PTS-STARTPTS,scale=270:-2,blackdetect=d={BLACK_MIN}:pic_th={share}:pix_th=0.10",
                      "-f", "null", "-"], seconds=seconds)
        if result.returncode != 0:
            raise CannotCheck("ffmpeg could not scan the picture.")
        found = []
        for start, end in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", result.stderr):
            start, end = float(start), float(end)
            fade = (start < 0.1 or end > seconds - 0.1) and end - start < EDGE_BLACK
            if not fade:
                found.append([round(start, 2), round(min(end, seconds), 2)])
        return found

    with ThreadPoolExecutor(2) as pool:
        black, most = pool.map(scan, (0.998, 0.98))
    return black, [s for s in most if not covered(s, black)]


def lit(video, stretch):
    """Return the average share of the picture, from 0 to 1, that is not black during this stretch."""
    start, end = stretch
    result = run(["ffmpeg", "-v", "error", "-nostdin", *LOCAL_AND_PIPE, "-ss", str(start),
                  "-i", str(video["path"]), "-map", "0:V:0", "-t", str(end - start), "-vf",
                  "scale=270:-2,format=gray,lut=y='255*gt(val,25)',signalstats,"
                  "metadata=print:key=lavfi.signalstats.YAVG:file=-", "-f", "null", "-"])
    shares = [float(value) / 255 for value in re.findall(r"YAVG=" + NUMBER, result.stdout)]
    return sum(shares) / len(shares) if shares else 0


def nearly_still(video, stretch):
    """True if the picture hardly moved during this stretch, apart from something short like a word appearing.

    The checker only reports 4 seconds without any movement, so one new word can hide a still part or bring it back.
    A slow zoom is different: it moves a little the whole time, so most half seconds show a change.
    """
    start, end = stretch
    result = run(["ffmpeg", "-v", "error", "-nostdin", *LOCAL_AND_PIPE, "-ss", str(start),
                  "-i", str(video["path"]), "-map", "0:V:0", "-t", str(max(1, end - start - 0.5)), "-vf",  # not the cut after it
                  "setpts=PTS-STARTPTS,fps=2,scale=270:480,format=gray,signalstats,"
                  "metadata=print:key=lavfi.signalstats.YDIF:file=-", "-f", "null", "-"])
    steps = [float(value) for value in re.findall(r"YDIF=" + NUMBER, result.stdout)][1:]  # the first has nothing before it
    return bool(steps) and sum(step < STILL_STEP for step in steps) >= NEARLY_STILL * len(steps)


def overlap(a, b):
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))


def covered(stretch, others):
    """True if most of `stretch` lies inside `others`."""
    return sum(overlap(stretch, other) for other in others) > 0.5 * (stretch[1] - stretch[0])


def problems_in(checks, seconds, black, almost=()):
    """Turn a list of checks into {id: problem}, in words that say what a viewer would see."""
    found = {}

    def add(key, level, text, stretches=None):
        if key not in found or level == "FAIL" and found[key]["level"] == "WARN":
            found[key] = {"id": key, "level": level, "text": text, "stretches": stretches}

    if black:
        add("black", "FAIL", "the picture is black", black)
    if almost:
        add("almost_black", "WARN", "the picture is almost all black", list(almost))
    all_black = sum(end - start for start, end in black) > 0.95 * seconds
    for item in checks:
        key, status, detail, data = item["id"], item["status"], item["detail"], item["data"]
        if status not in ("FAIL", "WARN"):
            continue
        if key == "black_bars":
            if all_black:
                add("black", "FAIL", "the picture is black all the way through", [[0.0, seconds]])
            elif data.get("certain", True):
                where = {"top and bottom": "above and below", "left and right": "beside"}.get(data.get("side"), "around")
                add("bars", status, f"there are black bars {where} the picture")
            elif not black and not almost:
                add("bars", status, DARK_EDGES)
        elif key == "audio_track":
            add("no_audio", status, "there is no sound (no audio track)")
        elif key == "loudness":
            if status == "FAIL":
                add("no_audio", status, "the sound is practically silent")
            elif "very quiet" in detail:
                add("quiet", status, "the sound is very quiet")
            else:
                add("clipping", status, "the sound is so loud it may distort")
        elif key == "dead_air":
            add("silence", status, "there is silence", data["gaps"])
        elif key == "frozen_picture":
            still = [s for s in data["stretches"] if not covered(s, black)]  # black is reported once, as black
            if still:
                add("frozen", status, "the picture is frozen", still)
        elif key == "glitches":
            for side, stretches in data["strips"].items():
                add(f"strip_{side}", status, f"there is an empty dark strip at the {side} of the picture", stretches)
            if data["slabs"]:
                add("flicker", status, "a black block flickers over the picture", data["slabs"])
        elif key == "duration" and data["picture_stops"] is None:
            add("picture_ends", status, "the picture stops before the sound does")
        elif key in ("duration", "whole_file"):
            add("cutoff", status, "the video file is cut off or damaged")
    return found


def measure(path):
    """Return everything known about one video. `path` is a full path."""
    if not path.is_file():
        raise CannotCheck(f"no file found named '{path.name}'.")
    found = checker.check(path)
    black, almost = find_black(path, found["seconds"])
    return {**found, "path": path, "black": black,
            "problems": problems_in(found["checks"], found["seconds"], black, almost)}

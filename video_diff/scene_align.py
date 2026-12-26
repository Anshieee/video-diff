"""Line up two versions of a video that have different lengths, and find what really changed.

    result = align_videos("old.mp4", "new.mp4")
    for moment in result.moments:          # at most three, in the order they play
        print(moment.kind, moment.old_at, moment.new_at, moment.severity, moment.box)

How it works:
1. Read both videos once each, as small pictures ten times a second.
2. Line the pictures up in order (Needleman-Wunsch with an extra "hold" step). A scene that only moved or was held
   for longer lines up for free. A scene that only one video has is skipped, which costs a little.
3. Pictures that lined up are compared pixel by pixel. Stretches that did not line up are split into scenes, and scenes
   in the same place in both videos are paired: a pair is "changed", what is left over is "added" or "removed".
4. Every change is checked again on the videos' own frames, so a slide-in caught a moment apart does not count, and
   neither does a scene whose last frame stays on screen for longer.

match_videos() stops after step 2. It only says where each moment of the new video was in the old one.

Videos of the same length don't need any of this. biggest_changes() in pictures.py is much faster for those.
"""
import json
import math
import shutil
import tempfile
from pathlib import Path
from typing import List, NamedTuple, Optional, Tuple

from . import tools
from .tools import LOCAL_ONLY, CannotCheck, helpers, results
from .words import clock, plural

MAX_SECONDS = 1200     # only this much of each video is read
MAX_RATE = 10          # pictures a second
MIN_RATE = 2           # long videos get fewer, down to this
MAX_SAMPLES = 600      # what decides how many a long video gets
WIDTH = 320            # size of the small pictures
GRID = 32              # blocks across and down, for soft changes over a large area
TILES = 16             # blocks across and down, for lining up

# What counts as different. The first four are the same as in pictures.py, but video files store brightness as 16 to 235,
# so its 40 and 8 out of 255 are 34 and 7 here.
CHANGED_PIXEL = 34     # re-encoding the same picture stays well under this
CHANGED_SHARE = 0.002  # this much of the picture has to change before it is worth showing
SOFT_PIXEL = 7         # a softer change, such as a warmer colour, averaged over a block
SOFT_SHARE = 0.05      # and it has to cover this much of the picture
COLOUR_PIXEL = 30      # a change of colour alone, such as red text turning green
COLOUR_SHARE = 0.004

# Lining up. How unlike two pictures are goes from 0 (the same) to about 1 (nothing in common) or more.
SKIP = 0.45            # cost of leaving out one picture
REPLACE = 0.75         # pictures more unlike than this are not the same scene. Less than two skips, so that a scene
                       # that was redone stays in its place
HOLD = 0.4             # cost of holding a picture for one step longer. Only a little less than leaving it out, or it would
                       # be cheaper to turn a removed scene into the next one and then hold that for longer
BROKEN = 0.7           # the same for a part of the new video that is known to be broken, such as a black scene. It is a
                       # little cheaper, because it more likely took the place of an old scene than a brand-new one did
DOUBTFUL = 0.2         # next to a broken part, a scene this unlike its partner may be a new one that took the broken one's place
STRICT = 3             # a held picture is the same picture, so there any difference counts this much more
SHARP = 3              # weight of writing and other sharp detail, compared with brightness and colour
FAINT = 64             # detail this faint does not count: a blank picture is not unlike another one with some noise

# Movement: the typical brightness difference of a tile, out of 255.
CUT = 10.0             # a jump this big between two pictures starts a new scene
STILL = 0.6            # below this, nothing is sliding or fading in
MIN_SCENE = 0.5        # seconds: anything shorter is part of a transition
MIN_MOVING = 1.2       # seconds: a stretch that never settles has to be this long to be a scene
MIN_HOLD = 0.3         # seconds: a picture that stays this much longer is worth a look at the frame it really is
NEARBY = 0.4           # seconds either side to look for the same picture before calling it changed
QUIET_GAP = 1.0        # seconds without a difference that separate two changes in one scene
MARK_UP_TO = 0.4       # an outline around more of the picture than this says nothing
MAX_MOMENTS = 3
MAX_TIMINGS = 3        # parts that got longer or shorter to name, the rest are only counted

Span = Tuple[float, float]
Box = Tuple[float, float, float, float]


class CannotAlign(CannotCheck):
    """The two videos could not be lined up, for example because one of them could not be read."""


class Moment(NamedTuple):
    """One thing worth showing.

    kind (str): "changed", "added" or "removed".
    old_at (float | None): seconds into the old video, or None for an added scene. Use it as is with `ffmpeg -ss`.
    new_at (float | None): seconds into the new video, or None for a removed scene.
    severity (float): share of the picture that differs, 0 to 1. Always 1 for added and removed scenes.
    box (tuple | None): (left, top, right, bottom) around the difference, each 0 to 1 of the width or height.
        None for added and removed scenes.
    outline (bool): True if the box is small enough to be worth drawing.
    old_span, new_span (tuple | None): (start, end) in seconds of the scene this belongs to, in each video.
    place (float): seconds into the new video where this belongs, also for a removed scene.
    """
    kind: str
    old_at: Optional[float]
    new_at: Optional[float]
    severity: float
    box: Optional[Box]
    outline: bool
    old_span: Optional[Span]
    new_span: Optional[Span]
    place: float


def in_order(moment):
    """For sorting moments the way they play. Scenes that were removed in a row all have the same place in the new video."""
    return moment.place, moment.old_at or 0


class Scene(NamedTuple):
    """One stretch of the two videos, side by side.

    kind (str): "same", "changed", "added" or "removed".
    old_span, new_span (tuple | None): (start, end) in seconds, None on the side that does not have it.
    """
    kind: str
    old_span: Optional[Span]
    new_span: Optional[Span]

    @property
    def shift(self) -> float:
        """Seconds this scene starts later than before (negative: earlier). 0 if only one video has it."""
        return round(self.new_span[0] - self.old_span[0], 2) if self.old_span and self.new_span else 0.0

    @property
    def longer(self) -> float:
        """Seconds this scene lasts longer than before (negative: shorter). 0 if only one video has it."""
        if not self.old_span or not self.new_span:
            return 0.0
        return round((self.new_span[1] - self.new_span[0]) - (self.old_span[1] - self.old_span[0]), 2)


class Alignment(NamedTuple):
    """What align_videos() returns.

    moments (list[Moment]): the few worth showing, in the order they play. Empty if nothing changed but the timing.
    changes (list[Moment]): every change that was found, in the order they play.
    scenes (list[Scene]): both videos from start to end.
    old_seconds, new_seconds (float): how long the pictures of each video last.
    note (str): why the pictures were not compared, or "".
    old_times (list[float | None]): for each picture of the new video, `rate` a second: seconds into the old video where
        the same scene is, or None if it does not have that scene. See old_time().
    guesses (list[float | None]): the same for a broken part that lined up with nothing, though it may well have been a scene
        of the old video. See guess().
    """
    moments: List[Moment]
    changes: List[Moment]
    scenes: List[Scene]
    old_seconds: float
    new_seconds: float
    note: str
    old_times: List[Optional[float]] = []
    rate: float = 1.0
    guesses: List[Optional[float]] = []

    def covers(self, at) -> bool:
        """True if the new video was read as far as this. Only the first MAX_SECONDS are."""
        return bool(self.old_times) and at < self.new_seconds + 0.5

    def old_time(self, at) -> Optional[float]:
        """Seconds into the old video that show the scene of the new one at `at`. None if the old one does not have it."""
        if not self.covers(at):
            return None
        number = min(max(round(at * self.rate), 0), len(self.old_times) - 1)
        was, step = self.old_times[number], 1 / self.rate
        return None if was is None else round(max(was + min(max(at - number / self.rate, -step), step), 0), 3)

    def guess(self, at) -> Optional[float]:
        """Where the broken scene at `at` probably was in the old video, if old_time() finds nothing but may be wrong. Or None."""
        number = round(at * self.rate)
        return self.guesses[number] if 0 <= number < len(self.guesses) else None


# ---------------------------------------------------------------- reading a video

def _run(command, **options):
    """Like tools.run(), which stops everything on Ctrl-C, but whatever goes wrong is a CannotAlign."""
    try:
        return tools.run(command, **options)
    except CannotCheck as problem:
        raise CannotAlign(str(problem))


class _Video:
    """A video file and what ffprobe says about it."""

    def __init__(self, path):
        self.path = str(path)
        # Ask for everything. The name for only the rotation is too new for ffmpeg 4.4, which Ubuntu 22.04 has.
        result = _run(["ffprobe", "-v", "error", *LOCAL_ONLY, "-select_streams", "V:0", "-show_streams", "-show_format",
                       "-of", "json", self.path])
        try:
            report = json.loads(result.stdout)
            stream = report["streams"][0]
            self.length = float(stream.get("duration") or report["format"]["duration"])
            self.ratio = stream["width"] / stream["height"]
        except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError):
            raise CannotAlign(f"{Path(self.path).name} could not be read as a video")
        across, _, down = (stream.get("sample_aspect_ratio") or "1:1").partition(":")
        if across.isdigit() and down.isdigit() and int(across) and int(down):
            self.ratio *= int(across) / int(down)
        if any(abs(side.get("rotation") or 0) % 180 == 90 for side in stream.get("side_data_list", [])):
            self.ratio = 1 / self.ratio
        top, _, bottom = (stream.get("avg_frame_rate") or "").partition("/")
        rate = int(top) / int(bottom) if top.isdigit() and bottom.isdigit() and int(top) and int(bottom) else 30
        self.rate = min(max(rate, MAX_RATE), 60)


class _Pictures:
    """Small pictures from one video, evenly spaced in time.

    fine[i] is a yuv420p picture, grid[i] and tiles[i] are the same picture as GRID and TILES blocks a side.
    looks[i] is what lining up goes by: the blocks, and how much writing and other sharp detail each of them has.
    The fine ones of a whole video are a lot of data, so they stay on disk if there is a folder for them.
    """

    def __init__(self, video, size, rate, start=0.0, length=None, keep=None):
        width, height = size
        with tempfile.TemporaryDirectory() as folder:
            names = [str(keep or Path(folder) / "fine"), *(str(Path(folder) / name) for name in ("grid", "tiles", "sharp"))]
            # round=up gives the picture that is on screen at exactly start + number / rate
            graph = (f"[0:V:0]fps={rate}:round=up:start_time=0,scale={width}:{height}:out_range=tv,format=yuv420p,split=5[a][b][c][f][g];"
                     f"[b]format=yuv444p,scale={GRID}:{GRID}:flags=area[d];[c]format=yuv444p,scale={TILES}:{TILES}:flags=area[e];"
                     f"[f]format=gray[h];[g]format=gray,gblur=4[i];[h][i]blend=all_mode=difference,scale={TILES}:{TILES}:flags=area[j]")
            outputs = [part for label, name in zip("adej", names) for part in ("-map", f"[{label}]", "-f", "rawvideo", "-y", name)]
            result = _run(["ffmpeg", "-v", "error", "-nostdin", *LOCAL_ONLY, "-ss", f"{start:.3f}", "-t",
                           f"{length or MAX_SECONDS:.3f}", "-i", video.path, "-filter_complex", graph, *outputs],
                          text=False, seconds=2 * min(video.length, MAX_SECONDS))
            fine = _OnDisk(keep, width * height * 3 // 2) if keep else _cut(names[0], width * height * 3 // 2)
            self.fine, self.grid = fine, _cut(names[1], GRID * GRID * 3)
            self.tiles = [tuple(map(float, part)) for part in _cut(names[2], TILES * TILES * 3)]
            sharp = _cut(names[3], TILES * TILES)
        count = min(map(len, (self.fine, self.grid, self.tiles, sharp)))
        self.looks = [tiles + tuple(SHARP * value for value in part) for tiles, part in zip(self.tiles, sharp)]
        self.detail = [sum(map(_variance, _planes(tiles))) + math.dist(look[len(tiles):], [0] * len(sharp[0])) ** 2 / TILES ** 2
                       for tiles, look in zip(self.tiles, self.looks)] if keep else []
        if length is None and (not count or result.returncode):  # half a video would look like removed scenes
            words = result.stderr.decode("utf-8", "replace").strip().splitlines()
            raise CannotAlign(f"{Path(video.path).name} could not be read to the end" + (f" ({words[-1]})" if words else ""))
        self.count, self.rate, self.start = count, rate, start
        # How much the picture changed since the one before
        self.moved = [0.0] + [_apart(a, b) for a, b in zip(self.tiles, self.tiles[1:])]

    def movement(self, i):
        """How much is moving around picture i, to the one before or the one after."""
        return max(self.moved[i:i + 2])

    def time(self, i):
        """Seconds into the video, a hair early so that `ffmpeg -ss` lands on this very frame."""
        return max(0.0, round(self.start + i / self.rate - 0.002, 3))

    def span(self, first, last):
        """(start, end) in seconds of pictures first to last."""
        return round(first / self.rate, 2), round((last + 1) / self.rate, 2)


class _OnDisk:
    """Reads one picture at a time from a file full of them."""

    def __init__(self, path, step):
        self.path, self.step = Path(path), step

    def __len__(self):
        return self.path.stat().st_size // self.step if self.path.exists() else 0

    def __getitem__(self, i):
        with open(self.path, "rb") as file:
            file.seek(i * self.step)
            return file.read(self.step)


def _cut(path, step):
    """Read a file full of pictures into a list."""
    data = Path(path).read_bytes() if Path(path).exists() else b""
    return [data[i:i + step] for i in range(0, len(data) - step + 1, step)]


def _planes(tiles):
    """Brightness and the two colours of a picture made of tiles."""
    return [tiles[n:n + TILES ** 2] for n in range(0, len(tiles), TILES ** 2)]


def _variance(values):
    return math.dist(values, [sum(values) / len(values)] * len(values)) ** 2 / len(values)


def _apart(a, b):
    """Distance between two pictures made of tiles: 0 is the same, 255 is black against white."""
    return math.dist(a, b) / TILES


def _unlike(one, i, two, j):
    """How unlike picture i of one video is to picture j of another: 0 is the same, about 1 is nothing in common.

    The difference is measured against how much there is to see. So one new label in a busy chart is a small change, and
    two titles on the same dark background are not alike, even though most of the picture is the same.
    """
    return _apart(one.looks[i], two.looks[j]) ** 2 / (one.detail[i] + two.detail[j] + FAINT)


# ---------------------------------------------------------------- comparing two pictures

class _Limits:
    """Finds the bytes that differ by more than a limit.

    Plain Python is slow at this, so it subtracts whole pictures as one huge number, with room between the bytes.
    """

    def __init__(self, limits):
        self.size, pairs = len(limits), len(limits) // 2
        self.keep = int.from_bytes(b"\xff\x00" * pairs, "little")
        self.flag = int.from_bytes(b"\x00\x02" * pairs, "little")
        self.room = [int.from_bytes(b"".join((511 - limit).to_bytes(2, "little") for limit in limits[side::2]), "little")
                     for side in (0, 1)]

    def over(self, a, others):
        """Return one byte for each byte of a: 1 if it is outside the range of the others by more than the limit, else 0."""
        a = int.from_bytes(a, "little")
        above, below = [self.flag] * 2, [self.flag] * 2
        for b in others:
            b = int.from_bytes(b, "little")
            for side, room in enumerate(self.room):
                x, y = a >> 8 * side & self.keep, b >> 8 * side & self.keep
                above[side] &= x + room - y
                below[side] &= y + room - x
        return ((above[0] | below[0]) >> 9 | (above[1] | below[1]) >> 1).to_bytes(self.size, "little")


class _Eye:
    """Decides if two pictures look different, and where."""

    def __init__(self, size):
        self.width, self.height = size
        self.area = self.width * self.height
        self.fine = _Limits(bytes([CHANGED_PIXEL]) * self.area + bytes([COLOUR_PIXEL]) * (self.area // 2))
        self.grid = _Limits(bytes([SOFT_PIXEL]) * (GRID * GRID * 3))

    def _masks(self, one, i, two, others):
        """[(mask, width, height, share that is worth showing), ...] for each kind of difference."""
        fine = self.fine.over(one.fine[i], [two.fine[k] for k in others])
        grid = self.grid.over(one.grid[i], [two.grid[k] for k in others])
        area, quarter, blocks = self.area, self.area // 4, GRID * GRID
        half = (self.width // 2, self.height // 2, COLOUR_SHARE)
        return [(fine[:area], self.width, self.height, CHANGED_SHARE),
                (fine[area:area + quarter], *half), (fine[area + quarter:], *half),
                *((grid[start:start + blocks], GRID, GRID, SOFT_SHARE) for start in range(0, 3 * blocks, blocks))]

    def signal(self, one, i, two, *others):
        """How different picture i of one video is from picture(s) of another. 1 or more is worth showing.

        With several others, a spot only counts if none of them comes near it, and it is not between them either. So a
        slide, a fade or a slow zoom does not count, even if everything on screen moves at its own pace.
        """
        if len(others) == 1 and one.fine[i] == two.fine[others[0]]:
            return 0.0
        return max(mask.count(1) / (width * height * worth) for mask, width, height, worth in self._masks(one, i, two, others))

    def look(self, one, i, two, others):
        """Return (share of the picture that differs, box around it)."""
        share, boxes = 0.0, []
        for mask, width, height, worth in self._masks(one, i, two, others):
            part = mask.count(1) / (width * height)
            if part >= worth:
                share = max(share, part)
                rows = [mask.count(1, y * width, (y + 1) * width) for y in range(height)]
                columns = [mask[x::width].count(1) for x in range(width)]
                (left, right), (top, bottom) = _bulk(columns), _bulk(rows)
                boxes.append((left / width, top / height, right / width, bottom / height))
        return share, boxes

    def alike(self, one, i, two, j):
        """True if two pictures are so close that showing both adds nothing."""
        return self.fine.over(one.fine[i], [two.fine[j]]).count(1, 0, self.area) < 0.02 * self.area


def _bulk(counts):
    """First and last-plus-one place that hold nearly everything. A few lone pixels must not stretch the box."""
    stray, ends = sum(counts) // 200, []
    for way in (range(len(counts)), range(len(counts) - 1, -1, -1)):
        seen = 0
        for place in way:
            seen += counts[place]
            if seen > stray:
                ends.append(place)
                break
    return ends[0], ends[1] + 1


# ---------------------------------------------------------------- lining up

def find_cuts(video):
    """Return the numbers of the pictures that start a new scene, after a hard cut or a quick transition.

    video (_Pictures): the small pictures of one video.
    """
    moved, cuts, i = video.moved, set(), 1
    while i < video.count:
        if moved[i] < STILL:
            i += 1
            continue
        end = i
        while end + 1 < video.count and moved[end + 1] >= STILL:
            end += 1
        # Pictures i to end are moving. If that is a short transition between two scenes, there is one cut in it.
        if end - i < MIN_MOVING * video.rate and _apart(video.tiles[i - 1], video.tiles[end]) > CUT:
            cuts.add(max(range(i, end + 1), key=lambda k: moved[k]))
        else:  # something moves all the time, so only a jump that stands out is a cut
            for k in range(i, end + 1):
                around = moved[max(1, k - 3):k] + moved[k + 1:k + 4]
                if moved[k] > CUT and moved[k] > 3 * (sorted(around)[len(around) // 2] if around else 0):
                    cuts.add(k)
        i = end + 1
    return sorted(cuts)


def line_up(old, new, broken=()):
    """Line two videos up without changing the order of either (Needleman-Wunsch with a "hold" step).

    old, new (_Pictures): the small pictures of each video, at the same rate.
    broken: numbers of the pictures of the new video that are known to be broken.
    Returns a list of (i, j): old picture i goes with new picture j. None means the other video has nothing for it.
    """
    wide = new.count + 1
    steps = bytearray((old.count + 1) * wide)  # 0: both, 1: skip old, 2: hold new, 3: skip new, 4: hold old
    above = [j * SKIP for j in range(wide)]
    steps[:wide] = b"\x03" * wide
    details = [(look, (detail + FAINT) * TILES ** 2) for look, detail in zip(new.looks, new.detail)]
    most = [REPLACE] + [BROKEN if j in broken else REPLACE for j in range(new.count)]
    for i, look in enumerate(old.looks, 1):
        detail = old.detail[i - 1] * TILES ** 2
        row, at = [i * SKIP], i * wide
        steps[at] = 1
        left = row[0]
        for j, gap in enumerate([math.dist(look, other) ** 2 / (detail + rest) for other, rest in details], 1):  # _unlike()
            held = STRICT * gap + HOLD
            aside, how = (SKIP, 0) if held > SKIP else (held, 1)
            best, step = above[j - 1] + (gap if gap < most[j] else most[j]), 0
            if above[j] + aside < best:
                best, step = above[j] + aside, 1 + how
            if left + aside < best:
                best, step = left + aside, 3 + how
            steps[at + j] = step
            row.append(best)
            left = best
        above = row
    path, i, j = [], old.count, new.count
    while i or j:
        step = steps[i * wide + j]
        path.append((None if step == 3 else i - 1, None if step == 1 else j - 1))
        i -= step in (0, 1, 2)
        j -= step in (0, 3, 4)
    return path[::-1]


def _old_numbers(path, count, cuts):
    """For each picture of the new video: the number of the old picture that shows the same scene, or None.

    path: what line_up() returned. count (int): how many pictures the new video has. cuts: the cuts in the new video.
    A scene that is longer now has pictures without a partner. If a quarter of it has one, those take the closest one.
    """
    partner, numbers = {}, []
    for i, j in path:
        if i is not None and j is not None:
            partner.setdefault(j, i)
    for first, last in _pieces(range(count), cuts):
        known = [j for j in range(first, last + 1) if j in partner]
        for j in range(first, last + 1):
            numbers.append(partner[min(known, key=lambda k: abs(k - j))] if 4 * len(known) > last - first else None)
    return numbers


def _stretches(path, old, new, cuts):
    """Cut the path into [(matched, pairs or (old numbers, new numbers)), ...].

    Skips too short to be a scene are treated as matched, so a jerky slide does not fall apart. Then matches too short
    to mean anything between two skipped parts are treated as skipped.
    """
    runs, last = [], (None, None)
    for i, j in path:  # runs that both videos have, without a cut, and runs that only one has
        both = i is not None and j is not None
        cut = both and (i in cuts[0] and i != last[0] or j in cuts[1] and j != last[1])
        if not runs or runs[-1][0] != both or cut:
            runs.append([both, []])
        runs[-1][1].append((i, j))
        last = i, j
    for run in runs:
        if run[0]:  # in the same place, but is it the same scene?
            run[0] = 4 * sum(_unlike(old, i, new, j) < REPLACE for i, j in run[1]) >= len(run[1])

    def merge(wanted, change):
        merged = []
        for number, (matched, pairs) in enumerate(runs):
            if wanted is not None and matched != wanted and change(number, pairs):
                matched, pairs = wanted, _spread(pairs) if wanted else pairs
            if merged and merged[-1][0] == matched:
                merged[-1][1].extend(pairs)
            else:
                merged.append([matched, list(pairs)])
        return merged

    short = MIN_SCENE * old.rate
    runs = merge(None, None)
    runs = merge(True, lambda n, pairs: max(sum(i is not None for i, _ in pairs), sum(j is not None for _, j in pairs)) < short)
    runs = merge(False, lambda n, pairs: 0 < n < len(runs) - 1 and len(pairs) < short)
    return [(True, pairs) if matched else (False, (sorted({i for i, _ in pairs if i is not None}),
                                                   sorted({j for _, j in pairs if j is not None})))
            for matched, pairs in runs]


def _spread(pairs):
    """Pair up a few skipped pictures from both sides evenly. If only one side has any, nothing took their place."""
    left, right = [i for i, _ in pairs if i is not None], [j for _, j in pairs if j is not None]
    if not left or not right:
        return []
    steps = max(len(left), len(right))
    return [(left[n * len(left) // steps], right[n * len(right) // steps]) for n in range(steps)]


def _pieces(numbers, cuts):
    """Split picture numbers into [(first, last), ...] at the cuts."""
    pieces = []
    for number in numbers:
        if pieces and number not in cuts:
            pieces[-1][1] = number
        else:
            pieces.append([number, number])
    return [tuple(piece) for piece in pieces]


def _is_scene(video, piece):
    """True if a stretch is long enough to be a scene and not only the way from one scene to the next."""
    first, last = piece
    seconds = (last - first + 1) / video.rate
    still = sum(video.moved[k] < STILL for k in range(first + 1, last + 1)) / video.rate
    return seconds >= MIN_MOVING or seconds >= MIN_SCENE and still >= 0.2


def settled(video, first, last, count=1):
    """Return up to `count` picture numbers from first to last where nothing is sliding or fading in.

    Late is better than early: titles and charts build up, so the end of a still part shows the finished picture.
    """
    def cost(k):
        place = (k - first + 0.5) / (last - first + 1)
        return max(video.movement(k), STILL) + abs(place - 0.7) + 5 * (place > 0.95 or place < 0.05)

    picked = []
    for k in sorted(range(first, last + 1), key=cost):
        if all(abs(k - other) >= (last - first + 1) / (count + 1) for other in picked):
            picked.append(k)
            if len(picked) == count:
                break
    return picked


def _pair_up(costs):
    """Pair as many rows with columns as possible, in order, for the lowest total. Returns [(row, column), ...]."""
    rows, columns = len(costs), len(costs[0])
    must = 1e6  # leaving out one of the shorter side
    skip_row, skip_column = must * (rows <= columns), must * (columns <= rows)
    best = {(0, 0): (0.0, None)}
    for r in range(rows + 1):
        for c in range(columns + 1):
            ways = []
            if r and c:
                ways.append((best[r - 1, c - 1][0] + costs[r - 1][c - 1], (r - 1, c - 1)))
            if r:
                ways.append((best[r - 1, c][0] + skip_row, (r - 1, c)))
            if c:
                ways.append((best[r, c - 1][0] + skip_column, (r, c - 1)))
            if ways:
                best[r, c] = min(ways)
    pairs, at = [], (rows, columns)
    while at != (0, 0):
        before = best[at][1]
        if before[0] < at[0] and before[1] < at[1]:
            pairs.append(before)
        at = before
    return pairs[::-1]


# ---------------------------------------------------------------- what really changed

class _Search:
    """Goes through two lined-up videos and collects the changes.

    judge (bool): False if only the scenes are wanted, and not whether they look different.
    broken: (start, end) in seconds of each part of the new video that is known to be broken.
    """

    def __init__(self, videos, size, rate, folder, judge=True, broken=()):
        self.videos, self.size, self.eye, self.judge = videos, size, _Eye(size), judge
        self.old, self.new = self.both(lambda item: _Pictures(item[1], size, rate, keep=Path(folder) / item[0]),
                                       zip(("old", "new"), videos))
        self.cuts = [set(find_cuts(video)) for video in (self.old, self.new)]
        self.parts = []  # (kind or None, old span, new span, moments), in the order they play
        self.broken = {j for start, end in broken for j in range(math.ceil(start * rate), math.ceil(end * rate))}
        self.hold = None, None, None  # the last place where stays() looked, its frames, and a picture that is one of them
        self.shown = {}  # for each moment: its picture numbers, and the first and last picture that differ, in each video

    @staticmethod
    def both(work, items):
        with helpers(2) as pool:
            return results([pool.submit(work, item) for item in items])

    def run(self):
        self.ends = [0, 0]  # how far each video has been covered
        path = line_up(self.old, self.new, self.broken)
        self.old_times = [None if i is None else i / self.old.rate for i in _old_numbers(path, self.new.count, self.cuts[1])]
        self.guesses = self.guess_broken(path) if self.broken else []
        stretches = _stretches(path, self.old, self.new, self.cuts)
        self.in_both = [set(range(video.count)).difference(*(part[side] for matched, part in stretches if not matched))
                        for side, video in enumerate((self.old, self.new))]
        for matched, part in stretches:
            if matched:
                self.matched(part)
            else:
                self.unmatched(*part)
        # If only the first part of a video was read, its last scenes may well be in the part of the other that was not.
        while self.parts and self.parts[-1][0] and any(video.length > MAX_SECONDS for video in self.videos):
            self.parts.pop()
        self.changes = [moment for *_, moments in self.parts for moment in moments]
        steady = [moment for moment in self.changes if not self.in_passing(moment)]
        self.changes = [m for m in self.changes if m in steady or self.lasts(m) >= MIN_SCENE and
                        not (self.lasts(m) < MIN_MOVING and any(self.touching(m, other) for other in steady))]
        self.scenes = [Scene(kind or ("changed" if any(m in self.changes for m in moments) else "same"), old, new)
                       for kind, old, new, moments in self.parts]
        return self

    def guess_broken(self, path):
        """For each picture of the new video: seconds into the old one where a broken part may have been, or None.

        If a new scene sits right next to a broken one, either of the two can be taken for the scene that was there. If the
        new scene is, the broken one is left without a partner, as if the old video never had it. What gives it away is that
        the new scene hardly looks like its partner.
        """
        partner = {j: i for i, j in path if i is not None and j is not None}
        pieces, guesses = _pieces(range(self.new.count), self.cuts[1]), [None] * self.new.count
        for number, (first, last) in enumerate(pieces):
            piece = range(first, last + 1)
            if self.broken.isdisjoint(piece) or any(self.old_times[j] is not None for j in piece):
                continue
            beside = []
            for start, end in pieces[max(number - 1, 0):number] + pieces[number + 1:number + 2]:
                pairs = [(partner[j], j) for j in range(start, end + 1) if j in partner]
                unlike = sorted(_unlike(self.old, i, self.new, j) for i, j in pairs)
                if pairs and unlike[len(pairs) // 2] > DOUBTFUL:
                    beside.append((unlike[len(pairs) // 2], pairs[0][0], pairs[-1][0]))
            if beside:
                _, start, end = max(beside)
                for j in piece:
                    guesses[j] = round((start + (end - start) * (j - first) / max(last - first, 1)) / self.old.rate, 3)
        return guesses

    def in_passing(self, moment):
        """True if a change could only be caught while something was sliding or fading."""
        return moment.kind == "changed" and any(map(self.moving, (self.old, self.new), self.shown[moment][0]))

    def lasts(self, moment):
        """How many seconds a difference is on screen."""
        return max(last - first for first, last in self.shown[moment][1:] if last is not None) / self.old.rate

    def touching(self, one, two):
        """True if two changes follow each other directly. Then the way from one scene to the next is no news."""
        near = MIN_SCENE * self.old.rate
        return all(a and b and a[0] - near <= b[1] and b[0] - near <= a[1]
                   for a, b in zip(self.shown[one][1:], self.shown[two][1:]) if a and b)

    # ---- parts that lined up

    def matched(self, pairs):
        """Split at the cuts of either video, then look for differences scene by scene."""
        groups, last = [], (0, 0)
        for i, j in pairs:
            starts = i in self.cuts[0] and i != last[0] or j in self.cuts[1] and j != last[1]
            if not groups or starts and len(groups[-1]) >= MIN_SCENE * self.old.rate:
                groups.append([])
            groups[-1].append((i, j))
            last = i, j
        for group in groups:
            (i, j), (i_end, j_end) = group[0], group[-1]
            spans = self.old.span(i, i_end), self.new.span(j, j_end)
            self.parts.append((None, *spans, self.differences(group, spans) if self.judge else []))
            self.ends = [i_end + 1, j_end + 1]

    def differences(self, pairs, spans):
        """Return a moment for each difference inside one scene."""
        clusters = []
        for number, (i, j) in enumerate(pairs):
            if number and j == pairs[number - 1][1]:  # old pictures that were trimmed away, not changed
                continue
            signal = self.eye.signal(self.old, i, self.new, j)
            if signal >= 1 and not self.held(pairs, number):
                if not clusters or number - clusters[-1][-1][0] > QUIET_GAP * self.old.rate:
                    clusters.append([])
                clusters[-1].append((number, i, j, signal))
        found = []
        for cluster in clusters:
            real = [(self.unexplained(i, j), i, j) for _, i, j, _ in self.some(cluster)]
            real = [item for item in real if item[0] >= 1]
            if not real:
                continue
            peak = max(signal for signal, _, _ in real)
            # A clear difference, at a moment when nothing is moving, near the middle
            order = sorted((self.moving(self.old, i) or self.moving(self.new, j), abs(n - len(real) / 2), i, j)
                           for n, (signal, i, j) in enumerate(real) if signal >= 0.5 * peak)
            for _, _, i, j in order[:3]:
                moment = self.confirm(i, j, spans)
                if moment:
                    self.shown[moment] = (i, j), (cluster[0][1], cluster[-1][1]), (cluster[0][2], cluster[-1][2])
                    found.append(moment)
                    break
        return found

    def held(self, pairs, number):
        """True if the new picture of this pair is only one that stays on screen for longer than it did."""
        i, j = pairs[number]
        reach = math.ceil(MIN_HOLD * self.old.rate)
        first = last = number
        while first and number - first < reach and pairs[first - 1][0] == i:
            first -= 1
        while last + 1 < len(pairs) and last - number < reach and pairs[last + 1][0] == i:
            last += 1
        return last - first >= reach and min(self.new.moved[j:j + 2]) < STILL and self.stays(1, j, i)

    def stays(self, side, k, at):
        """True if picture k of one video (0: old, 1: new) is a frame that the other one has around its picture `at`.

        Lining up can't see that. When a scene is moving, the frame that stays on screen is most likely one between two of
        the small pictures, so it is a little different from both.
        """
        video = (self.old, self.new)[side]
        place, frames, known = self.hold
        if place != (side, at):
            place, frames, known = (side, at), self.frames(1 - side, at / video.rate), None
        same = known is not None and self.eye.signal(video, k, video, known) < 1 or any(
            self.eye.signal(video, k, frames, n) < 1 for n in range(frames.count))
        self.hold = place, frames, k if same and known is None else known  # not the last one, or a slow fade passes in small steps
        return same

    def frames(self, side, at):
        """Every frame of one video (0: old, 1: new) that is close to `at` seconds."""
        video = self.videos[side]
        start = max(0, round((at - NEARBY) * video.rate)) / video.rate
        return _Pictures(video, self.size, video.rate, start, at + NEARBY - start + 0.5 / video.rate)

    def moving(self, video, i):
        """True if something is sliding or fading in or out at picture i."""
        return any(self.eye.signal(video, i, video, k) >= 1 for k in (i - 1, i + 1) if 0 <= k < video.count)

    @staticmethod
    def some(items, count=24):
        """Up to `count` of the items, evenly spread."""
        return items if len(items) <= count else [items[n * len(items) // count] for n in range(count)]

    def unexplained(self, i, j):
        """How different two pictures still are once everything on screen a moment earlier or later is allowed for."""
        reach = max(1, int(NEARBY * self.old.rate))
        return max(self.eye.signal(self.old, i, self.new, *range(max(0, j - reach), min(self.new.count, j + reach + 1))),
                   self.eye.signal(self.new, j, self.old, *range(max(0, i - reach), min(self.old.count, i + reach + 1))))

    def confirm(self, i, j, spans):
        """Check a change on the videos' own frames around it. Returns a Moment, or None if it was only timing."""
        times = i / self.old.rate, j / self.new.rate
        was, now = self.both(lambda item: self.frames(*item), enumerate(times))
        if not was.count or not now.count:  # a damaged file that cannot be read from the middle
            return None
        a, b = (min(part.count - 1, round((at - part.start) * part.rate)) for part, at in zip((was, now), times))
        sides = [(was, a, now, range(now.count)), (now, b, was, range(was.count))]
        if max(self.eye.signal(one, k, two, *others) for one, k, two, others in sides) < 1:
            return None
        shares, boxes = zip(*(self.eye.look(*side) for side in sides))
        box = tuple(round(end(values), 4) for end, values in zip((min, min, max, max), zip(*boxes[0], *boxes[1])))
        outline = (box[2] - box[0]) * (box[3] - box[1]) < MARK_UP_TO
        # Show the frame of the new video that fits best, but do not move away from the middle for next to nothing
        fits = [self.eye.signal(was, a, now, k) for k in range(now.count)]
        b = min((k for k in range(now.count) if fits[k] <= 1.1 * min(fits) + 0.1), key=lambda k: abs(k - b))
        return Moment("changed", was.time(a), now.time(b), round(max(shares), 4), box, outline, *spans, now.time(b))

    # ---- parts that did not line up

    def unmatched(self, left, right):
        """Pair the scenes in the same place in both videos. What is left over was added or removed."""
        videos = self.old, self.new
        parts = [[piece for piece in _pieces(numbers, cuts) if _is_scene(video, piece)]
                 for video, numbers, cuts in zip(videos, (left, right), self.cuts)]
        looks = [[settled(video, *piece, count=5) for piece in side] for video, side in zip(videos, parts)]
        pairs = []
        if all(parts):
            close = [[self.closest(parts[0][a], looks[0][a], parts[1][b], looks[1][b]) for b in range(len(parts[1]))]
                     for a in range(len(parts[0]))]
            pairs = _pair_up([[item[0] for item in row] for row in close])
        old_used, new_used = {a for a, _ in pairs}, {b for _, b in pairs}
        at = list(self.ends)
        a = b = 0
        while a < len(parts[0]) or b < len(parts[1]):  # in the order they play
            if a < len(parts[0]) and a not in old_used:
                self.alone("removed", self.old, parts[0][a], at)
                at[0] = parts[0][a][1] + 1
                a += 1
            elif b < len(parts[1]) and b not in new_used:
                self.alone("added", self.new, parts[1][b], at)
                at[1] = parts[1][b][1] + 1
                b += 1
            else:
                _, i, j = close[a][b]
                spans = self.old.span(*parts[0][a]), self.new.span(*parts[1][b])
                moment = self.confirm(i, j, spans) if self.judge and self.unexplained(i, j) >= 1 else None
                if moment:
                    self.shown[moment] = (i, j), parts[0][a], parts[1][b]
                self.parts.append((None, *spans, [moment] if moment else []))
                at = [parts[0][a][1] + 1, parts[1][b][1] + 1]
                a, b = a + 1, b + 1
        self.ends = [numbers[-1] + 1 if numbers else end for numbers, end in zip((left, right), self.ends)]

    def closest(self, piece, looks, other, other_looks):
        """The two settled pictures that show the same step of two scenes best: (cost, i, j)."""
        def place(k, part):
            return (k - part[0]) / (part[1] - part[0] + 1)
        return min((_unlike(self.old, i, self.new, j) + 0.5 * abs(place(i, piece) - place(j, other)), i, j)
                   for i in looks for j in other_looks)

    def alone(self, kind, video, piece, at):
        """A scene that only one video has, unless it is the scene next to it going on for longer.

        at (list): how far each video had been covered before this scene.
        """
        first, last = piece
        side = int(video is self.new)
        best = settled(video, first, last)[0]
        cuts, in_both = self.cuts[side], self.in_both[side]
        long = round(MIN_SCENE * video.rate)
        before, after = range(first - long, first), range(last + 1, last + 1 + long)
        # It has to be like the closest picture and like one a little further away, because one of them may be in a fade
        beside = [(before[0], before[-1])] * all(k in in_both and k + 1 not in cuts for k in before) + \
                 [(after[0], after[-1])] * all(k in in_both and k not in cuts for k in after)
        if any(max(_unlike(video, best, video, k) for k in both) < SKIP for both in beside) or (
                max(video.moved[first + 1:last + 1], default=0) < STILL and self.stays(side, best, at[1 - side])):
            return self.go_on(side, piece)
        span, shown = video.span(first, last), video.time(best)
        spans, times = ((span, None), (shown, None)) if kind == "removed" else ((None, span), (None, shown))
        moment = Moment(kind, *times, 1.0, None, False, *spans, round((first if side else at[1]) / self.new.rate, 2))
        self.shown[moment] = (best, best), *((piece, None) if kind == "removed" else (None, piece))
        self.parts.append((kind, *spans, [moment]))

    def go_on(self, side, piece):
        """This part belongs to the scene before it, which now lasts longer or shorter. So count it there."""
        span = (self.old, self.new)[side].span(*piece)
        if self.parts and self.parts[-1][0] is None and self.parts[-1][1 + side][1] == span[0]:
            part = list(self.parts[-1])
            part[1 + side] = part[1 + side][0], span[1]
            self.parts[-1] = tuple(part)

    # ---- choosing what to show

    def choose(self, limit):
        """Pick the strongest change, added scene and removed scene first, then fill up. Never the same picture twice."""
        def strength(moment):
            span = moment.new_span or moment.old_span
            return moment.severity if moment.kind == "changed" else span[1] - span[0]

        groups = [sorted((m for m in self.changes if m.kind == kind), key=strength, reverse=True)
                  for kind in ("changed", "added", "removed")]
        order = [group[0] for group in groups if group] + [m for group in groups for m in group[1:]]
        order.sort(key=self.in_passing)  # something caught halfway through a fade is the last choice
        picked = []
        for moment in order:
            if len(picked) < limit and not any(self.repeats(moment, other) for other in picked):
                picked.append(moment)
        return sorted(picked, key=in_order)

    def repeats(self, one, two):
        if one.kind != two.kind:
            return False
        sides = [(video, n) for n, (video, at) in enumerate(((self.old, one.old_at), (self.new, one.new_at))) if at is not None]
        return all(self.eye.alike(video, self.shown[one][0][n], video, self.shown[two][0][n]) for video, n in sides)


# ---------------------------------------------------------------- the front door

def align_videos(old_path, new_path, limit=MAX_MOMENTS) -> Alignment:
    """Line up two versions of a video and find what changed, whatever their lengths.

    old_path, new_path (str | Path): the video before and after the change.
    limit (int): how many moments to pick at most.
    Returns an Alignment. Raises CannotAlign if a video cannot be read.
    """
    return _align(old_path, new_path, limit)


def match_videos(old_path, new_path, broken=()) -> Alignment:
    """Find out where each moment of the new video was in the old one. See Alignment.old_time().

    This is for a video that is broken, so "what looks different" would say nothing new: it has no moments and no changes.

    broken: (start, end) in seconds of each broken part of the new video, such as a black scene.
    Raises CannotAlign if a video cannot be read.
    """
    return _align(old_path, new_path, 0, judge=False, broken=broken)


def _align(*words, **options):
    try:
        return _search(*words, **options)
    except OSError as problem:
        raise CannotAlign(f"temporary files cannot be saved ({problem.strerror})")


def _search(old_path, new_path, limit, **options):
    videos = _Video(old_path), _Video(new_path)
    old, new = videos
    if abs(old.ratio / new.ratio - 1) > 0.02:
        return Alignment([], [], [], round(old.length, 2), round(new.length, 2), "the video changed shape")
    ratio = min(max(new.ratio, 0.4), 4)
    size = WIDTH, round(WIDTH / ratio / 4) * 4
    longest = min(max(old.length, new.length, 0.1), MAX_SECONDS)
    rate = min(MAX_RATE, max(MIN_RATE, int(MAX_SAMPLES / longest)))
    with tempfile.TemporaryDirectory() as folder:
        needed = sum(min(video.length, MAX_SECONDS) for video in videos) * rate * 1.6 * size[0] * size[1]
        if shutil.disk_usage(folder).free < needed:  # say so now, and not after filling up the disk
            raise CannotAlign(f"that needs {needed / 1e6:.0f} MB of free space for temporary files")
        search = _Search(videos, size, rate, folder, **options).run()
        changes = sorted(search.changes, key=in_order) if search.judge else []
        return Alignment(search.choose(limit), changes, search.scenes,
                         round(search.old.count / rate, 2), round(search.new.count / rate, 2), "", search.old_times, rate, search.guesses)


def sentence(moment) -> str:
    """Say what happened at one moment, in plain words."""
    if moment.kind == "changed":
        return (f"Changed: {clock(moment.old_at, True)} before, {clock(moment.new_at, True)} after "
                f"({max(moment.severity, 0.001):.1%} of the picture)")
    start, end = moment.new_span or moment.old_span
    return (f"{moment.kind.capitalize()}: a scene of {end - start:.1f}s at {clock(start, True)} in the "
            f"{'new' if moment.new_span else 'old'} video")


def timings(result) -> List[str]:
    """One line for each scene that now lasts longer or shorter. Only the biggest few are named."""
    scenes = [scene for scene in result.scenes if abs(scene.longer) >= MIN_SCENE]
    named = sorted(scenes, key=lambda scene: -abs(scene.longer))[:MAX_TIMINGS]
    lines = [f"Timing{' only' if scene.kind == 'same' else ''}: the part from {clock(scene.old_span[0], True)} now lasts "
             f"{abs(scene.longer):.1f}s {'longer' if scene.longer > 0 else 'shorter'}" for scene in scenes if scene in named]
    more = len(scenes) - len(named)
    return lines + ([f"Timing: {plural(more, 'more part')} got longer or shorter"] if more else [])


def describe(result) -> List[str]:
    """Say everything that happened, one line for each moment and each scene that now lasts longer or shorter."""
    lines = [sentence(moment) for moment in result.moments]
    more = len(result.changes) - len(result.moments)
    if more:
        lines.append(f"{plural(more, 'more change')}, listed in video-diff.json")
    lines += timings(result)
    if not lines and abs(result.old_seconds - result.new_seconds) < 0.25:
        lines.append("The picture did not change, and lasts as long as before")
    return lines or ["Timing only: the length changed, and no visible change was found"]

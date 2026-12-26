"""Pick the moments worth looking at, and draw before/after pictures of them with nothing but ffmpeg."""
import re
import tempfile
from pathlib import Path

from .compare import other_length, size_of
from .decode import BLOCKS, GRAY, THUMB_SIZE, THUMBS, play
from .tools import LOCAL_AND_PIPE, LOCAL_ONLY, NUMBER, helpers, run
from .words import clock, span

MAX_PICTURES = 5
CHANGED_PIXEL = 40    # out of 255: re-encoding the same picture stays well under this
CHANGED_SHARE = 0.002  # this much of the picture has to change before it is worth showing
SOFT_PIXEL = 8         # a softer change, such as a warmer colour: averaged over big blocks, re-encoding stays under this
SOFT_SHARE = 0.05      # and it has to cover this much of the picture
MAX_CHANGES = 3        # scenes to show when nothing got worse but the picture changed
MARK_UP_TO = 0.4       # only outline a change that covers less of the picture than this, or the outline says nothing
SETTLE = 2.0           # look this many seconds either side for a moment when nothing is sliding or fading in
READ_AT_ONCE = 4     # single pictures to look up at the same time
PANEL = 640          # the longer side of each picture, in pixels
TITLES = {  # problems you can see, so they are worth a picture
    "black": "BLACK", "almost_black": "ALMOST BLACK", "frozen": "FROZEN", "bars": "BLACK BARS", "shape": "NEW SIZE",
    "too_short": "TOO SHORT", "cutoff": "FILE CUT OFF", "flicker": "FLICKER",
    **{f"strip_{side}": "EMPTY STRIP" for side in ("top", "bottom", "left", "right")},
}
FONT = {  # 5x7 letters, so labels work even when ffmpeg was built without text support
    "A": "0E11111F111111", "B": "1E11111E11111E", "C": "0E11101010110E", "D": "1E11111111111E",
    "E": "1F10101E10101F", "F": "1F10101E101010", "G": "0E11101713110F", "H": "1111111F111111",
    "I": "0E04040404040E", "J": "0702020202120C", "K": "11121418141211", "L": "1010101010101F",
    "M": "111B1515111111", "N": "11111915131111", "O": "0E11111111110E", "P": "1E11111E101010",
    "Q": "0E11111115120D", "R": "1E11111E141211", "S": "0F10100E01011E", "T": "1F040404040404",
    "U": "1111111111110E", "V": "11111111110A04", "W": "1111111515150A", "X": "11110A040A1111",
    "Y": "11110A04040404", "Z": "1F01020408101F", "0": "0E11131519110E", "1": "040C040404040E",
    "2": "0E11010204081F", "3": "1F02040201110E", "4": "02060A121F0202", "5": "1F101E0101110E",
    "6": "0608101E11110E", "7": "1F010204080808", "8": "0E11110E11110E", "9": "0E11110F01020C",
    ":": "000C0C000C0C00", ".": "00000000000C0C", "-": "0000001F000000", " ": "00000000000000",
}


class Canvas:
    def __init__(self, width, height, color):
        self.width, self.height = width, height
        self.pixels = bytearray(bytes(color) * (width * height))

    def paste(self, x, y, width, height, data):
        for row in range(height):
            start = ((y + row) * self.width + x) * 3
            self.pixels[start:start + width * 3] = data[row * width * 3:(row + 1) * width * 3]

    def fill(self, x, y, width, height, color):
        self.paste(x, y, width, height, bytes(color) * (width * height))

    def text(self, middle, y, words, scale, color=(255, 255, 255)):
        words = words.upper()
        x = middle - (len(words) * 6 - 1) * scale // 2
        for letter in words:
            glyph = bytes.fromhex(FONT.get(letter, FONT[" "]))
            for row, bits in enumerate(glyph):
                for column in range(5):
                    if bits & (16 >> column):
                        self.fill(x + column * scale, y + row * scale, scale, scale, color)
            x += 6 * scale


def panel_size(video):
    """The size to show this video at, keeping its shape."""
    ratio = min(max(video["ratio"], 0.4), 2.5)
    width, height = (PANEL, PANEL / ratio) if ratio > 1 else (PANEL * ratio, PANEL)
    return int(width) // 2 * 2, int(height) // 2 * 2


def grab(video, at, *sizes):
    """Return one frame as RGB bytes in each of these sizes. Each is None if the video has no frame there."""
    if video is None or at > video["seconds"]:
        return [None] * len(sizes)
    jobs = [("0:V:0", f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                      f"pad={width}:{height}:-1:-1:color=0x808080,format=rgb24",
             ("-frames:v", "1", "-f", "rawvideo", str(number))) for number, (width, height) in enumerate(sizes)]
    found = play(video["path"], jobs, at=at)[1]
    frames = [found.get(str(number), b"") for number in range(len(sizes))]
    return [frame if len(frame) == width * height * 3 else None for frame, (width, height) in zip(frames, sizes)]


def grab_both(old, new, times, *sizes):
    """Return {time: [old pictures, new pictures]}, with a picture for each size. They are all read at the same time."""
    with helpers(READ_AT_ONCE) as pool:
        waiting = {at: [pool.submit(grab, video, at, *sizes) for video in (old, new)] for at in times}
        return {at: [job.result() for job in jobs] for at, jobs in waiting.items()}


def changed_box(before, after, width, height):
    """Return (left, top, right, bottom) around what changed, or None if that is nothing or a big part of the picture."""
    spots = [(x, y) for y in range(0, height, 2) for x in range(0, width, 2)
             if any(abs(before[i] - after[i]) > CHANGED_PIXEL for i in range((y * width + x) * 3, (y * width + x) * 3 + 3))]
    if len(spots) < CHANGED_SHARE / 2 * width * height / 4:
        return None
    stray = len(spots) // 200  # a few lone pixels must not stretch the box
    across, down = (sorted(values)[stray:len(spots) - stray] for values in zip(*spots))
    left, top, right, bottom = across[0], down[0], across[-1] + 2, down[-1] + 2
    return (left, top, right, bottom) if (right - left) * (bottom - top) < MARK_UP_TO * width * height else None


def outline(canvas, x, y, size, box):
    """Draw a yellow line with a dark edge just outside the box, so it does not hide what is inside."""
    left, top, right, bottom = box
    for space, thick, color in ((18, 6, (0, 0, 0)), (17, 4, (255, 214, 10))):
        a, b = max(left - space, 0), max(top - space, 0)
        c, d = min(right + space, size[0]), min(bottom + space, size[1])
        for part in ((a, b, c - a, thick), (a, d - thick, c - a, thick), (a, b, thick, d - b), (c - thick, b, thick, d - b)):
            canvas.fill(x + part[0], y + part[1], part[2], part[3], color)


def picture(target, old, new, at, title, level, frames, work):
    """Save one labelled before/after JPEG (only the new side when there is nothing to compare with).

    `frames` is what grab_both() found at this moment.
    Returns None if that did not work, else whether the changed part is outlined.
    """
    sides = [("AFTER" if old else "NEW", new)]
    if old:
        sides.insert(0, ("BEFORE", old))
    width, height = panel_size(new)
    stacked = width > height  # wide videos go one above the other, so they stay big enough to see
    gap, top, label_height = 16, 52, 60
    across, down = (1, len(sides)) if stacked else (len(sides), 1)
    canvas = Canvas(max(across * (width + gap) + gap, 380), top + down * (label_height + height) + gap, (32, 34, 38))
    canvas.fill(0, 0, canvas.width, 52, {"FAIL": (176, 32, 32), "WARN": (150, 96, 0)}.get(level, (60, 84, 120)))
    scale = max(1, min(3, (canvas.width - 16) // (len(title) * 6)))
    canvas.text(canvas.width // 2, 26 - 7 * scale // 2, title, scale)
    letters = min(4, (width - 8) // (13 * 6)) or 1
    frames = [frame for frame, in frames[-len(sides):]]
    box = changed_box(*frames, width, height) if level == "INFO" and None not in frames else None
    for number, (label, video) in enumerate(sides):
        x = gap if stacked else (canvas.width - across * (width + gap) + gap) // 2 + number * (width + gap)
        y = top + label_height + (number * (label_height + height) if stacked else 0)
        canvas.text(x + width // 2, y - 40, f"{label}  {clock(at, tenths=True)}", letters)
        canvas.fill(x - 2, y - 2, width + 4, height + 4, (120, 124, 132))
        if frames[number]:
            canvas.paste(x, y, width, height, frames[number])
            if box:
                outline(canvas, x, y, (width, height), box)
        else:
            canvas.fill(x, y, width, height, (58, 60, 66))
            canvas.text(x + width // 2, y + height // 2 - 10, "VIDEO HAS ENDED" if video and at > video["seconds"] else "NO PICTURE", min(3, letters))
    source = work / "picture.ppm"
    source.write_bytes(f"P6\n{canvas.width} {canvas.height}\n255\n".encode() + bytes(canvas.pixels))
    run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(source), "-frames:v", "1", "-q:v", "5",
         "-update", "1", target.name], folder=target.parent)  # ffmpeg can misread a folder name such as "100%d"
    return bool(box) if target.is_file() and target.stat().st_size else None


def most_different(old, new, count):
    """Times where the two videos look least alike (spread out), or evenly spaced without an old video."""
    def samples(video):
        data = video.get("copies", {}).get("thumbs") or run(
            ["ffmpeg", "-v", "error", "-nostdin", *LOCAL_ONLY, "-i", str(video["path"]), "-map", "0:V:0", "-vf", THUMBS,
             "-f", "rawvideo", "-"], text=False).stdout
        return [data[i:i + THUMB_SIZE] for i in range(0, len(data) - THUMB_SIZE + 1, THUMB_SIZE)]

    seconds = new["seconds"]
    spread = [seconds * (i + 1) / (count + 1) for i in range(count)]
    if not old:
        return spread
    first, second = samples(old), samples(new)
    scored = sorted(((sum(abs(a - b) for a, b in zip(x, y)) / THUMB_SIZE, i / 2)
                     for i, (x, y) in enumerate(zip(first, second))), key=lambda s: (-s[0], s[1]))
    picked = []
    for score, at in scored:
        if len(picked) < count and score > 4 and all(abs(at - other) >= seconds / (count + 2) for other in picked):
            picked.append(at)
    return sorted(picked) or spread[:1]


def biggest_changes(old, new, frames=None):
    """Return up to MAX_CHANGES times, in different scenes, where the pictures differ most. Same length only.

    These are not problems. They only give a person something to look at when no check can explain the change.
    `frames` is a dictionary to keep the frames of those moments in, so they don't have to be read again.
    """
    if other_length(old, new) or size_of(old) != size_of(new):
        return []
    with tempfile.TemporaryDirectory() as folder, helpers(READ_AT_ONCE) as pool:
        def small(name, graph):
            """For both videos: a file, the filters it still needs, and how much there is to play. A copy is ready to use."""
            # If they store colours differently, ffmpeg has to see both videos to make them match before comparing.
            alike_stored = old.get("colours") == new.get("colours")
            for number, video in enumerate((old, new)):
                copy = alike_stored and video.get("copies", {}).get(name)
                if copy:
                    path = Path(folder, f"{name}-{number}")
                    path.write_bytes(copy)
                yield (path, "null", 0) if copy else (video["path"], graph, video["seconds"])

        gray = list(small("gray", GRAY))
        changed = clear_changes(*gray)
        ranking = sorted((at for at in changed if changed[at] >= CHANGED_SHARE), key=lambda at: (-changed[at], at))
        if not ranking:  # nothing stands out, so look for a soft change over a large area
            changed = soft_changes(*small("blocks", BLOCKS))
            ranking = sorted((at for at in changed if changed[at] >= SOFT_SHARE), key=lambda at: (-changed[at], at))
        if not ranking:
            return []
        moving = list(pool.map(movement, gray))

        def moves(at):
            return max(video.get(t, 0) for video in moving for t in (at, at + 0.5)) >= CHANGED_SHARE

        peaks, places = [], []
        for peak in ranking:
            if len(peaks) < 4 * MAX_CHANGES and all(abs(peak - other) > SETTLE for other in peaks):
                peaks.append(peak)
                near = [at for at in ranking if abs(at - peak) <= SETTLE and changed[at] >= 0.5 * changed[peak]]
                places.append(min(near, key=lambda t: (moves(t), abs(t - peak), t)))

    picked, frames = {}, {} if frames is None else frames
    while places and len(picked) < MAX_CHANGES:
        count = MAX_CHANGES - len(picked)  # at least this many are needed, so read them at the same time
        batch, places = places[:count], places[count:]
        for at, (before, after) in grab_both(old, new, batch, (64, 64), panel_size(new)).items():
            tiny = before[0], after[0]
            if None not in tiny and not any(alike(tiny, other) for other in picked.values()):
                picked[at] = tiny
                frames[at] = [before[1:], after[1:]]
    return sorted(picked)


def blend(graph, sources):
    """Run this comparison on one or two videos, see small() above, and return what it printed. They are [a] and [b]."""
    inputs = [word for path, _, _ in sources for word in (*LOCAL_AND_PIPE, "-i", str(path))]
    ready = "".join(f"[{number}:V:0]{filters}[{name}];" for number, ((_, filters, _), name) in enumerate(zip(sources, "ab")))
    return run(["ffmpeg", "-v", "error", "-nostdin", *inputs, "-filter_complex", ready + graph, "-f", "null", "-"],
               seconds=max(seconds for _, _, seconds in sources)).stdout


def shares(text):
    """{time: share of the picture that differs}, twice a second."""
    found = re.findall(r"pts_time:" + NUMBER + r"\s+lavfi\.signalstats\.YAVG=" + NUMBER, text)
    return {round(float(at) * 2) / 2: float(value) / 255 for at, value in found}


DIFFERENCE = "blend=all_mode=difference:shortest=1"
COUNT = f"lut=y='255*gt(val,{CHANGED_PIXEL})',signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-"


def clear_changes(old, new):
    """How much of the picture is clearly different in the other video."""
    return shares(blend(f"[a][b]{DIFFERENCE},{COUNT}", (old, new)))


def movement(source):
    """How much of the picture is different from half a second before, in the same video."""
    return shares(blend(f"[a]split[now][b];[b]setpts=PTS+0.5/TB[before];[now][before]{DIFFERENCE},{COUNT}", (source,)))


def soft_changes(old, new):
    """{time: share of the picture with a slightly different colour or brightness}, twice a second."""
    over = f"'255*gt(val,{SOFT_PIXEL})'"
    text = blend(f"[a][b]{DIFFERENCE},lut=y={over}:u={over}:v={over},signalstats,metadata=print:file=-", (old, new))
    found = {}
    for frame in text.split("frame:")[1:]:
        at = re.search(r"pts_time:" + NUMBER, frame)
        levels = re.findall(r"signalstats\.[YUV]AVG=" + NUMBER, frame)
        if at and levels:
            found[round(float(at[1]) * 2) / 2] = max(map(float, levels)) / 255
    return found


def alike(some, others):
    """True if both the old and the new picture look like ones already picked."""
    return all(sum(abs(a - b) > CHANGED_PIXEL for a, b in zip(x, y)) < 0.02 * len(x) for x, y in zip(some, others))


def choose_moments(problems, old, new):
    """Pick (time, title, level) for the pictures: the middle of each bad stretch first."""
    moments = []
    visual = [p for p in problems if p["id"] in TITLES]
    for problem in visual:
        for start, end in (problem["stretches"] or [])[:3]:
            middle = (start + end) / 2
            if old and middle > old["seconds"] - 0.2 and start + 0.5 < old["seconds"] - 0.2:
                middle = (start + old["seconds"] - 0.2) / 2 + 0.25  # a moment both videos have
            moments.append((middle, f"{TITLES[problem['id']]} {span(start, end, ' - ')}",
                            problem["level"]))
    whole = [p for p in visual if not p["stretches"]]
    if whole and len(moments) < MAX_PICTURES:
        for at in most_different(old, new, 2):
            moments.append((at, TITLES[whole[0]["id"]], whole[0]["level"]))
    return moments[:MAX_PICTURES]

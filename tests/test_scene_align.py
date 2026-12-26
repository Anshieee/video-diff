"""Tests of lining up two videos of different lengths, with small made-up videos."""
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from video_diff import scene_align  # noqa: E402
from video_diff.scene_align import align_videos  # noqa: E402

SIZE = 640, 360
RATE = 30


def ffmpeg(*words):
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, words)], check=True)


def box(x, y, width, height, color="white", when=""):
    return f"drawbox=x={x}:y={y}:w={width}:h={height}:color={color}:t=fill" + (f":enable='{when}'" if when else "")


def words(x, y, count, color="white", height=14):
    """A row of small bars, about as big as a line of text."""
    return ",".join(box(x + 24 * n, y, 6 + 5 * (n * 7 % 3), height, color) for n in range(count))


def scene(color, seconds, *shapes):
    return color, seconds, shapes


def block(color, width=260, height=140, speed=0, x=0):
    """A coloured block that slides in from the left (or is there from the start, without a speed)."""
    return "slide", color, width, height, speed, x


# The scenes that the videos below are made of
TITLE = scene("0x101830", 2.5, words(200, 150, 10), box(200, 190, 240, 6, "0xF05090"))
CHART = scene("0x203040", 3, box(140, 120, 60, 180, "0x20D0F0"), box(240, 160, 60, 140, "0xA080F0"), words(140, 60, 8))
QUOTE = scene("0x283018", 3, words(100, 130, 18), words(100, 170, 14))
END = scene("0x401820", 2, box(260, 120, 120, 120, "0xF0C020"), words(230, 280, 7))
INTRO = scene("0x085050", 2, box(80, 80, 480, 40, "0xE0F0E0"), words(120, 200, 16))
SLIDE = scene("0x181818", 3, block("0xF07020", speed=300, x=280), words(60, 40, 6))
STORY = [TITLE, CHART, QUOTE, END]


def longer(what, seconds):
    return what[0], seconds, what[2]


def with_shapes(what, *shapes):
    return what[0], what[1], what[2] + shapes


class Videos(unittest.TestCase):
    """Makes videos and keeps them for all tests, because the same ones are used again."""
    MOVING = "gradients=s=640x360:r=30:d=8:speed=0.02:n=3:seed=5:c0=0x205080:c1=0xA04030:c2=0x30A060:x0=50:y0=50:x1=600:y1=300"

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.folder)
        cls.made = {}

    def video(self, scenes, *options, size=SIZE, rate=RATE, fade=0.0):
        """Make a video of these scenes and return its path. `fade` is how long one scene blends into the next."""
        key = repr((scenes, options, size, rate, fade))
        if key in self.made:
            return self.made[key]
        target = self.folder / f"{len(self.made)}.mp4"
        graph, names = [], []
        for number, (color, seconds, shapes) in enumerate(scenes):
            chain = [f"color={color}:s={size[0]}x{size[1]}:r={rate}:d={seconds}", "format=yuv444p"]
            slides = [shape for shape in shapes if isinstance(shape, tuple)]
            graph.append(",".join(chain + [shape for shape in shapes if isinstance(shape, str)]) + f"[s{number}]")
            last = f"s{number}"
            for part, (_, paint, width, height, speed, x) in enumerate(slides):
                left = f"min({x}\\,-{width}+t*{speed}*2)" if speed else x
                graph.append(f"color={paint}:s={width}x{height}:r={rate}:d={seconds}[b{number}{part}]")
                graph.append(f"[{last}][b{number}{part}]overlay=x={left}:y=110[s{number}{part}x]")
                last = f"s{number}{part}x"
            names.append(last)
        if fade:
            last, length = names[0], scenes[0][1]
            for number in range(1, len(scenes)):
                graph.append(f"[{last}][{names[number]}]xfade=duration={fade}:offset={length - fade}[x{number}]")
                last, length = f"x{number}", length + scenes[number][1] - fade
        else:
            graph.append("".join(f"[{name}]" for name in names) + f"concat=n={len(names)}[out]")
            last = "out"
        options = options or ("-crf", 18)
        ffmpeg("-filter_complex", ";".join(graph), "-map", f"[{last}]", "-c:v", "libx264", "-preset", "ultrafast",
               "-pix_fmt", "yuv420p", *options, target)
        self.made[key] = target
        return target

    def assert_quiet(self, result):
        self.assertEqual([], result.changes)
        self.assertEqual([], result.moments)
        self.assertEqual({"same"}, {part.kind for part in result.scenes})

    def kinds(self, result):
        return [moment.kind for moment in result.moments]

    def picture(self, path, at, size=SIZE):
        """One frame as RGB, taken the way video-diff takes it."""
        return subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{at:.3f}", "-i", str(path), "-frames:v", "1",
                               "-vf", f"scale={size[0]}:{size[1]},format=rgb24", "-f", "rawvideo", "-"],
                              capture_output=True).stdout


class NothingChanged(Videos):
    """Only the timing or the file changed, so there must be no false alarm."""

    def test_identical_videos(self):
        path = self.video(STORY)
        result = align_videos(path, path)
        self.assert_quiet(result)
        self.assertEqual({(0.0, 0.0)}, {(part.shift, part.longer) for part in result.scenes})
        self.assertAlmostEqual(10.5, result.old_seconds, delta=0.15)

    def test_a_scene_held_longer(self):
        slow = [TITLE, longer(CHART, 4.2), QUOTE, END]
        result = align_videos(self.video(STORY), self.video(slow))
        self.assert_quiet(result)
        self.assertAlmostEqual(1.2, sum(part.longer for part in result.scenes), delta=0.15)
        self.assertAlmostEqual(1.2, result.scenes[-1].shift, delta=0.15)

    def test_a_scene_cut_shorter(self):
        self.assert_quiet(align_videos(self.video(STORY), self.video([TITLE, CHART, longer(QUOTE, 1.4), END])))

    def test_outro_held_longer(self):
        result = align_videos(self.video(STORY), self.video(STORY[:3] + [longer(END, 6)]))
        self.assert_quiet(result)
        self.assertIn("4.0s longer", scene_align.describe(result)[0])

    def test_a_moving_scene_played_slower(self):
        old = self.video([TITLE, SLIDE, END])
        new = self.folder / "slower.mp4"
        ffmpeg("-i", old, "-vf", "setpts='if(lt(T,2.5),PTS,if(lt(T,5.5),(2.5+(T-2.5)*1.4)/TB,PTS+1.2/TB))',fps=30",
               "-c:v", "libx264", "-preset", "ultrafast", new)
        self.assert_quiet(align_videos(old, new))

    def held(self, path, at, seconds, name):
        """The same video, but the frame just before `at` stays on screen for longer. Then it goes on."""
        target = self.folder / f"{name}.mp4"
        ffmpeg("-i", path, "-filter_complex", f"[0:v]split[a][b];[a]trim=0:{at},tpad=stop_mode=clone:stop_duration={seconds}[c];"
               f"[b]trim={at},setpts=PTS-STARTPTS[d];[c][d]concat=n=2[e]", "-map", "[e]", "-c:v", "libx264", "-preset", "ultrafast",
               "-crf", 18, target)
        return target

    def test_a_moving_scene_whose_last_frame_stays_longer(self):
        # The frame that stays is one between two of the ten pictures a second, so it is a little unlike both.
        moving = self.folder / "moving.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=6", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", moving)
        slide = self.video([scene("0x181818", 6, block("0xF07020", speed=60))])
        for number, path in enumerate((moving, slide)):
            ending = self.folder / f"ending-{number}.mp4"
            ffmpeg("-i", path, "-vf", "tpad=stop_mode=clone:stop_duration=1.5", "-c:v", "libx264", "-preset", "ultrafast", "-crf", 18, ending)
            for name, longer_one in (("end", ending), ("middle", self.held(path, 2.97, 1.5, f"middle-{number}"))):
                for way, videos in (("longer", (path, longer_one)), ("shorter", (longer_one, path))):
                    with self.subTest((number, name, way)):
                        result = align_videos(*videos)
                        self.assert_quiet(result)
                        self.assertTrue(all("Timing" in line for line in scene_align.describe(result)))

    def test_a_change_in_a_scene_that_is_also_held_is_still_found(self):
        path = self.video([scene("0x181818", 6, block("0xF07020", speed=60))])
        held, edited = self.held(path, 2.97, 1.5, "held-too"), self.folder / "held-and-edited.mp4"
        ffmpeg("-i", held, "-vf", box(40, 40, 90, 40, when="between(t,2,4.4)"), "-c:v", "libx264", "-preset", "ultrafast", edited)
        changed, = align_videos(path, edited).moments
        self.assertEqual("changed", changed.kind)
        self.assertTrue(1.9 < changed.new_at < 4.5)

    def test_a_slow_fade_in_a_held_picture_does_not_pass_in_small_steps(self):
        """Such as a price that fades in at the end. Each picture is nearly the same as the last one, but not as the first.

        Known limit: many of these are still missed, such as in a wide video. The README says so.
        """
        moving, new = self.folder / "before-hold.mp4", self.folder / "hold-and-fade.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=360x640:r=30:d=4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", moving)
        ffmpeg("-i", moving, "-f", "lavfi", "-i", "color=white:s=44x44:r=30:d=9,format=yuva420p,fade=in:st=5:d=4:alpha=1", "-filter_complex",
               "[0]tpad=stop_mode=clone:stop_duration=5[a];[a][1]overlay=x=20:y=20", "-c:v", "libx264", "-preset", "ultrafast", "-crf", 18, new)
        moments = align_videos(moving, new).moments
        self.assertTrue(moments)
        self.assertTrue(all(moment.new_at > 5 for moment in moments), moments)

    def test_heavy_compression(self):
        for size in (SIZE, (360, 640)):
            with self.subTest(size=size):
                self.assert_quiet(align_videos(self.video([TITLE, SLIDE, CHART], size=size),
                                               self.video([TITLE, SLIDE, CHART], "-crf", 38, size=size)))

    def test_compression_noise_and_a_longer_scene(self):
        self.assert_quiet(align_videos(self.video(STORY), self.video([TITLE, CHART, longer(QUOTE, 4.5), END], "-crf", 36)))

    def test_same_picture_with_full_range_colours(self):
        old, new = self.video(STORY), self.folder / "full.mp4"
        ffmpeg("-i", old, "-vf", "scale=out_range=pc,format=yuv420p", "-color_range", "pc", "-c:v", "libx264", "-preset", "ultrafast", new)
        self.assert_quiet(align_videos(old, new))

    def test_other_size_and_frame_rate(self):
        old, new = self.video([TITLE, SLIDE, CHART]), self.folder / "bigger.mp4"
        ffmpeg("-i", old, "-vf", "scale=1280:720", "-r", 60, "-c:v", "libx264", "-preset", "ultrafast", new)
        self.assert_quiet(align_videos(old, new))

    def test_one_moving_scene_without_cuts(self):
        old, new, short = (self.folder / f"moving{n}.mp4" for n in range(3))
        ffmpeg("-f", "lavfi", "-i", self.MOVING, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", old)
        ffmpeg("-i", old, "-c:v", "libx264", "-preset", "ultrafast", "-crf", 30, new)
        self.assert_quiet(align_videos(old, new))
        ffmpeg("-i", old, "-t", 7.7, "-c:v", "libx264", "-preset", "ultrafast", short)
        self.assert_quiet(align_videos(old, short))


class SceneAddedOrRemoved(Videos):
    def test_intro_added(self):
        new = self.video([INTRO] + STORY)
        result = align_videos(self.video(STORY), new)
        self.assertEqual(["added"], [change.kind for change in result.changes])
        moment = result.moments[0]
        self.assertEqual((None, None, None), (moment.old_at, moment.old_span, moment.box))
        self.assertTrue(0 < moment.new_at < 2)
        self.assertAlmostEqual(2.0, moment.new_span[1], delta=0.15)
        self.assertEqual(["added"] + ["same"] * 4, [part.kind for part in result.scenes])
        for part in result.scenes[1:]:
            self.assertAlmostEqual(2.0, part.shift, delta=0.11)

    def test_intro_of_an_odd_length_before_a_moving_scene(self):
        # 2.0333 seconds, so no picture of the moving scene is taken at the same step in both videos
        result = align_videos(self.video([SLIDE, CHART]), self.video([longer(INTRO, 61 / 30), SLIDE, CHART]))
        self.assertEqual(["added"], [change.kind for change in result.changes])

    def test_middle_scene_removed(self):
        result = align_videos(self.video(STORY), self.video([TITLE, CHART, END]))
        self.assertEqual(["removed"], [change.kind for change in result.changes])
        moment = result.moments[0]
        self.assertIsNone(moment.new_at)
        self.assertTrue(5.5 < moment.old_at < 8.5)
        self.assertAlmostEqual(5.5, moment.place, delta=0.15)
        self.assertEqual(["same", "same", "removed", "same"], [part.kind for part in result.scenes])
        self.assertAlmostEqual(-3.0, result.scenes[-1].shift, delta=0.11)

    def test_scene_added_between_two_that_fade(self):
        old = self.video(STORY, fade=0.5)
        new = self.video([TITLE, CHART, INTRO, QUOTE, END], fade=0.5)
        result = align_videos(old, new)
        self.assertEqual(["added"], [change.kind for change in result.changes])
        self.assertTrue(5 < result.moments[0].new_at < 6.6)

    def test_two_scenes_added_in_a_row(self):
        result = align_videos(self.video([TITLE, END]), self.video([TITLE, CHART, QUOTE, END]))
        self.assertEqual(["added", "added"], self.kinds(result))

    def test_scenes_removed_in_a_row_are_in_order(self):
        old = [TITLE, longer(CHART, 1.5), QUOTE, longer(INTRO, 2.2), END]  # the longest one is in the middle
        result = align_videos(self.video(old), self.video([TITLE, END]))
        self.assertEqual(["removed"] * 3, self.kinds(result))
        self.assertEqual(sorted(moment.old_at for moment in result.moments), [moment.old_at for moment in result.moments])

    def test_one_added_and_another_removed(self):
        result = align_videos(self.video(STORY), self.video([INTRO, TITLE, CHART, END]))
        self.assertEqual(["added", "removed"], self.kinds(result))


class SceneChanged(Videos):
    LABEL = with_shapes(QUOTE, box(420, 260, 90, 24, "0xF04040"))

    def test_longer_outro_and_a_changed_scene_after_an_intro(self):
        new = self.video([INTRO, TITLE, CHART, self.LABEL, longer(END, 5)])
        result = align_videos(self.video(STORY), new)
        self.assertEqual(["added", "changed"], self.kinds(result))
        moment = result.moments[1]
        self.assertTrue(5.5 < moment.old_at < 8.5)
        self.assertAlmostEqual(2.0, moment.new_at - moment.old_at, delta=0.15)
        self.assertAlmostEqual(90 * 24 / (640 * 360), moment.severity, delta=0.004)
        for expected, got in zip((420 / 640, 260 / 360, 510 / 640, 284 / 360), moment.box):
            self.assertAlmostEqual(expected, got, delta=0.02)
        self.assertTrue(moment.outline)

    def test_the_times_can_be_used_as_they_are(self):
        old, new = self.video(STORY), self.video([INTRO, TITLE, CHART, self.LABEL, END])
        moment = [m for m in align_videos(old, new).moments if m.kind == "changed"][0]
        before, after = self.picture(old, moment.old_at), self.picture(new, moment.new_at)
        spots = [i // 3 for i in range(0, len(before), 3) if abs(before[i] - after[i]) > 60]
        self.assertGreater(len(spots), 1500)
        self.assertTrue(all(418 <= spot % 640 <= 512 and 258 <= spot // 640 <= 286 for spot in spots))

    def test_reworded_text_in_a_longer_scene(self):
        reworded = "0x283018", 4, (words(100, 130, 18), words(112, 170, 9))
        result = align_videos(self.video(STORY), self.video([TITLE, CHART, reworded, END]))
        self.assertEqual(["changed"], self.kinds(result))
        self.assertLess(result.moments[0].severity, 0.03)

    def test_colour_only(self):
        # The same brightness, so only the colour gives it away
        red, green = (("0x202020", 3, (box(200, 100, 160, 80, color),)) for color in ("0xC83030", "0x308030"))
        result = align_videos(self.video([TITLE, red]), self.video([INTRO, TITLE, green]))
        self.assertEqual(["added", "changed"], self.kinds(result))

    def test_slightly_warmer_background(self):
        warm = "0x40301C", 3, CHART[2]
        result = align_videos(self.video([TITLE, ("0x302C28", 3, CHART[2]), END]), self.video([INTRO, TITLE, warm, END]))
        self.assertEqual(["added", "changed"], self.kinds(result))

    def test_scene_redone_completely(self):
        result = align_videos(self.video(STORY), self.video([TITLE, INTRO, QUOTE, longer(END, 3)]))
        self.assertEqual(["changed"], self.kinds(result))
        moment = result.moments[0]
        self.assertTrue(2.5 < moment.old_at < 5.5 and 2.5 < moment.new_at < 4.5)
        self.assertGreater(moment.severity, 0.2)

    def test_scene_redone_and_another_added_before_it(self):
        brighter = "0x506080", 3, CHART[2]
        result = align_videos(self.video(STORY), self.video([TITLE, INTRO, brighter, QUOTE, END]))
        self.assertEqual(["added", "changed"], self.kinds(result))
        self.assertTrue(4.5 < result.moments[1].new_at < 7.5)

    def test_the_settled_picture_is_shown_and_not_the_slide_in(self):
        late = with_shapes(SLIDE, box(60, 300, 200, 20, "0x50F050"))
        moment = align_videos(self.video([TITLE, SLIDE]), self.video([INTRO, TITLE, late])).moments[1]
        self.assertGreater(moment.old_at, 2.5 + (280 + 260) / 600)  # the block has stopped by then
        self.assertLess(moment.severity, 0.03)

    def test_change_in_one_moving_scene_without_cuts(self):
        old, new = self.folder / "plain.mp4", self.folder / "logo.mp4"
        ffmpeg("-f", "lavfi", "-i", self.MOVING, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", old)
        ffmpeg("-i", old, "-vf", box(500, 30, 90, 40, "white", "gte(t,3)") + ",tpad=stop_mode=clone:stop_duration=2",
               "-c:v", "libx264", "-preset", "ultrafast", new)
        result = align_videos(old, new)
        # Known limit: a change in moving footage that is also held longer can be listed twice. It is never "added".
        self.assertEqual({"changed"}, {change.kind for change in result.changes})
        self.assertGreaterEqual(result.moments[0].new_at, 3)
        self.assertAlmostEqual(500 / 640, result.moments[0].box[0], delta=0.03)

    def test_at_most_three_moments_and_one_of_each_kind(self):
        old = [TITLE, CHART, QUOTE, END, SLIDE, INTRO]
        mark = box(20, 320, 120, 24, "0xF04040")
        new = [scene("0x506010", 2, words(60, 60, 20))] + [with_shapes(part, mark) for part in (TITLE, CHART, END, SLIDE)] + [INTRO]
        result = align_videos(self.video(old), self.video(new))
        self.assertEqual(3, len(result.moments))
        self.assertEqual({"added", "changed", "removed"}, set(self.kinds(result)))
        self.assertEqual(4, sum(change.kind == "changed" for change in result.changes))
        self.assertEqual(1, len(align_videos(self.video(old), self.video(new), limit=1).moments))

    def test_completely_different_videos(self):
        result = align_videos(self.video([TITLE, CHART]), self.video([INTRO, SLIDE, END]))
        self.assertTrue(result.moments)
        self.assertNotIn("same", [part.kind for part in result.scenes])


class Matched(Videos):
    """Where a broken part of the new video was in the old one, at times that are not the same any more."""

    def where(self, scenes, start, end):
        found = scene_align.match_videos(self.video(STORY), self.video(scenes), [(start, end)])
        self.assertEqual(([], []), (found.moments, found.changes))
        self.assertTrue(found.covers(end))
        self.assertFalse(found.covers(1000))
        return found.old_time((start + end) / 2)

    def test_a_black_scene_took_the_place_of_the_right_one(self):
        def black(seconds):
            return scene("black", seconds)
        for name, scenes, stretch, expected in (
                ("the first, after an intro", [INTRO, black(2.5), CHART, QUOTE, END], (2, 4.5), 1.25),
                ("one in the middle", [INTRO, TITLE, black(3), QUOTE, END], (4.5, 7.5), 4),
                ("the last", [INTRO, TITLE, CHART, QUOTE, black(2)], (10.5, 12.5), 9.5),
                ("after a scene that is gone", [CHART, black(3), END], (3, 6), 7)):
            with self.subTest(name):
                self.assertAlmostEqual(expected, self.where(scenes, *stretch), delta=0.11)
        self.assertTrue(2.5 <= self.where([TITLE, black(5), QUOTE, END], 2.5, 7.5) < 5.5, "longer than the scene it replaced")

    def test_a_black_scene_that_is_new(self):
        for scenes, stretch in (([TITLE, scene("black", 2), CHART, QUOTE, END], (2.5, 4.5)), (STORY + [scene("black", 2)], (10.5, 12.5))):
            self.assertIsNone(self.where(scenes, *stretch))


class OddInput(Videos):
    def test_changed_shape_is_not_compared(self):
        result = align_videos(self.video([TITLE]), self.video([TITLE], size=(360, 640)))
        self.assertEqual([], result.moments)
        self.assertEqual("the video changed shape", result.note)

    def test_files_that_are_not_videos(self):
        broken = self.folder / "broken.mp4"
        broken.write_bytes(b"not a video")
        good = self.video([TITLE])
        for old, new in ((good, broken), (broken, good), (good, self.folder / "missing.mp4")):
            with self.assertRaises(scene_align.CannotAlign):
                align_videos(old, new)

    def test_very_short_videos(self):
        tiny = self.video([longer(TITLE, 0.1)])
        self.assert_quiet(align_videos(tiny, tiny))
        self.assertTrue(align_videos(tiny, self.video(STORY)).moments)
        self.assertTrue(align_videos(self.video(STORY), tiny).moments)

    def test_long_video_gets_fewer_pictures_a_second(self):
        story = [longer(part, 40) for part in STORY]
        old = self.video(story, size=(160, 90), rate=10)
        new = self.video([INTRO] + story, size=(160, 90), rate=10)
        result = align_videos(old, new)
        self.assertEqual(["added"], [change.kind for change in result.changes])

    def test_sound_that_starts_before_the_picture(self):
        old, new = self.folder / "sound.mp4", self.folder / "later.mp4"
        ffmpeg("-i", self.video(STORY), "-f", "lavfi", "-i", "sine=d=12", "-c:v", "copy", "-c:a", "aac", old)
        ffmpeg("-f", "lavfi", "-i", "sine=d=14", "-itsoffset", 0.4, "-i", self.video([INTRO] + STORY), "-map", "1:v", "-map", "0:a",
               "-c:v", "copy", "-c:a", "aac", new)
        self.assertEqual(["added"], [change.kind for change in align_videos(old, new).changes])


class Words(Videos):
    def test_every_kind_of_change_is_described(self):
        result = align_videos(self.video(STORY), self.video([INTRO, TITLE, CHART, SceneChanged.LABEL]))
        self.assertEqual(["added", "changed", "removed"], self.kinds(result))
        lines = scene_align.describe(result)
        self.assertEqual("Added: a scene of 2.0s at 0:00.0 in the new video", lines[0])
        self.assertRegex(lines[1], r"^Changed: 0:0\d\.\d before, 0:\d\d\.\d after \(\d\.\d% of the picture\)$")
        self.assertEqual("Removed: a scene of 2.0s at 0:08.5 in the old video", lines[2])

    def test_a_missing_file_has_a_reason(self):
        with self.assertRaisesRegex(scene_align.CannotAlign, "missing.mp4 could not be read"):
            align_videos("missing.mp4", "missing.mp4")

    def test_only_the_biggest_timing_changes_are_named(self):
        scenes = [scene_align.Scene("same", (n, n + 1), (n, n + 1 + longer)) for n, longer in enumerate((1, 5, 0.1, 2, -3, 1))]
        result = scene_align.Alignment([], [], scenes, 6, 12, "")
        self.assertEqual(["Timing only: the part from 0:01.0 now lasts 5.0s longer",
                          "Timing only: the part from 0:03.0 now lasts 2.0s longer",
                          "Timing only: the part from 0:04.0 now lasts 3.0s shorter", "Timing: 2 more parts got longer or shorter"],
                         scene_align.describe(result))
        self.assertIn("lasts as long as before", scene_align.describe(result._replace(scenes=[], new_seconds=6.1))[0])
        self.assertIn("the length changed", scene_align.describe(result._replace(scenes=[]))[0])


class Trouble(Videos):
    def test_the_part_that_was_not_read_is_not_called_removed(self):
        with mock.patch.object(scene_align, "MAX_SECONDS", 8):
            result = align_videos(self.video(STORY), self.video([INTRO] + STORY))
        self.assertEqual(["added"], [change.kind for change in result.changes])
        self.assertNotIn("removed", [part.kind for part in result.scenes])

    def test_a_full_disk_is_noticed_before_the_work(self):
        with mock.patch.object(scene_align.shutil, "disk_usage", return_value=mock.Mock(free=1000)), \
                mock.patch.object(scene_align, "_Search") as search, \
                self.assertRaisesRegex(scene_align.CannotAlign, r"needs \d+ MB of free space for temporary files"):
            align_videos(self.video(STORY), self.video([INTRO] + STORY))
        search.assert_not_called()

    def test_anything_that_goes_wrong_is_the_same_error(self):
        path = self.video(STORY)
        with mock.patch.object(scene_align.tools, "run", side_effect=scene_align.CannotCheck("ffmpeg took longer than 600 seconds")), \
                self.assertRaisesRegex(scene_align.CannotAlign, "took longer"):
            align_videos(path, path)
        with mock.patch.object(tempfile, "TemporaryDirectory", side_effect=OSError(28, "No space left on device")), \
                self.assertRaisesRegex(scene_align.CannotAlign, "No space left"):
            align_videos(path, path)
        real = scene_align.tools.run

        def stops_halfway(command, **options):
            done = real(command, **options)
            return done if command[0] == "ffprobe" else subprocess.CompletedProcess(command, 1, b"", b"write error")
        with mock.patch.object(scene_align.tools, "run", stops_halfway), \
                self.assertRaisesRegex(scene_align.CannotAlign, r"could not be read to the end \(write error\)"):
            align_videos(path, path)


class Pieces(unittest.TestCase):
    """The parts that can go wrong quietly."""

    def test_byte_comparison_against_plain_python(self):
        chance = random.Random(7)
        limits = bytes(chance.choice((0, 7, 34, 200, 255)) for _ in range(600))
        find = scene_align._Limits(limits)
        for _ in range(20):
            a = bytes(chance.choice((0, 255, chance.randrange(256))) for _ in limits)
            others = [bytes(chance.choice((0, 255, chance.randrange(256))) for _ in limits) for _ in range(chance.randrange(1, 4))]
            expected = bytes(value > max(rest) + limit or value < min(rest) - limit
                             for value, limit, *rest in zip(a, limits, *others))
            self.assertEqual(expected, find.over(a, others))

    def test_pairs_as_many_as_possible_in_order(self):
        self.assertEqual([(0, 1)], scene_align._pair_up([[9, 1, 5]]))
        self.assertEqual([(0, 0), (1, 2)], scene_align._pair_up([[1, 9, 9], [9, 9, 1]]))
        self.assertEqual([(0, 0), (1, 1)], scene_align._pair_up([[9, 1], [1, 9]]))  # never crossing over
        self.assertEqual([(2, 0)], scene_align._pair_up([[5], [4], [1]]))

    def test_a_few_lone_pixels_do_not_stretch_the_box(self):
        self.assertEqual((10, 20), scene_align._bulk([1] + [0] * 9 + [100] * 10 + [0] * 5 + [1]))


if __name__ == "__main__":
    unittest.main()

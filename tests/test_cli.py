"""Tests of the video-diff command, run the way a person or a coding agent would run it."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import video_diff  # noqa: E402

CLIP = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac"]


def ffmpeg(*words):
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, words)], check=True)


class CommandCase(unittest.TestCase):
    """Makes three small videos. It holds no tests itself."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.work = Path(folder.name).resolve()
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x568:r=10:d=5", "-f", "lavfi", "-i", "sine=f=300:d=5", *CLIP,
               cls.work / "old.mp4")
        for name, look in (("broken", "drawbox=color=black:t=fill:enable='between(t,2,3.9)'"),
                           ("moved", "drawbox=x=40:y=400:w=90:h=60:color=white:t=fill:enable='gt(t,3)'")):
            ffmpeg("-i", cls.work / "old.mp4", "-vf", look, *CLIP, cls.work / f"{name}.mp4")
        shutil.copy(cls.work / "old.mp4", cls.work / "same.mp4")

    def setUp(self):
        self.out = self.work / "video-diff-out"  # the default, because everything runs inside `work`
        shutil.rmtree(self.out, ignore_errors=True)

    def command(self, *words, code=0, env=None):
        environment = {**os.environ, "PYTHONPATH": str(REPO), "PYTHONIOENCODING": "utf-8", **(env or {})}
        done = subprocess.run([sys.executable, "-m", "video_diff", *map(str, words)], cwd=self.work, capture_output=True,
                              text=True, encoding="utf-8", env=environment)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        return done

    def files(self):
        return sorted(path.name for path in self.out.iterdir())


class Basics(CommandCase):
    def test_two_names_are_enough(self):
        text = self.command("old.mp4", "broken.mp4", code=1).stdout
        self.assertIn("This change broke the video: the picture is black from 0:02 to 0:04.", text)
        self.assertIn("Try: Check that the scene's images", text)
        self.assertIn("Add --page", text)
        self.assertEqual(self.files(), [".gitignore", "before-after-1.jpg", "video-diff.json"])
        self.assertIn(str(self.out / "before-after-1.jpg"), text)

    def test_old_and_new_options_still_work(self):
        named = self.command("--old", "old.mp4", "--new", "broken.mp4", code=1).stdout
        self.assertEqual(named, self.command("old.mp4", "broken.mp4", code=1).stdout)

    def test_same_video_passes(self):
        text = self.command("old.mp4", "same.mp4").stdout
        self.assertTrue(text.startswith("\u2705 Nothing got worse.\n"), text)

    def test_page_says_exactly_where_it_is(self):
        text = self.command("old.mp4", "--page", "broken.mp4", code=1).stdout  # options may go anywhere
        page = Path(re.search(r"Side by side: +(.+)", text)[1])
        self.assertEqual(page, self.out / "before-after.html")
        html = page.read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'src="([^"]+\.mp4)"', html), ["../old.mp4", "../broken.mp4"])
        self.assertNotIn(str(self.work), html)

    def test_comment_only_when_asked(self):
        self.command("old.mp4", "broken.mp4", "--comment", code=1)
        self.assertTrue((self.out / "comment.md").read_text(encoding="utf-8").startswith("<!-- video-diff -->\n### "))
        self.command("old.mp4", "same.mp4")
        self.assertEqual(self.files(), [".gitignore", "video-diff.json"], "old results were left behind")

    def test_no_pictures(self):
        text = self.command("old.mp4", "moved.mp4", "--no-pictures").stdout
        self.assertEqual(self.files(), [".gitignore", "video-diff.json"])
        self.assertRegex(text, r"The video looks different\. No problem was found automatically, so look at 0:0[345]\.")

    def test_another_folder(self):
        self.command("old.mp4", "same.mp4", "--out", "100%d done/a:b", "--page")
        self.assertTrue((self.work / "100%d done" / "a:b" / "before-after.html").is_file())
        self.command("old.mp4", "broken.mp4", "--out", "100%d done/a:b", code=1)
        self.assertTrue((self.work / "100%d done" / "a:b" / "before-after-1.jpg").is_file())

    def test_a_folder_of_yours_is_left_alone(self):
        mine = self.work / "mine"
        mine.mkdir()
        (mine / "comment.md").write_text("my own notes")
        self.command("old.mp4", "same.mp4", "--out", "mine")
        self.assertEqual((mine / "comment.md").read_text(), "my own notes")
        self.assertFalse((mine / ".gitignore").exists())

    def test_name_that_starts_with_a_hyphen(self):
        shutil.copy(self.work / "same.mp4", self.work / "-new.mp4")
        self.command("old.mp4", "-new.mp4")

    def test_version_and_help(self):
        self.assertEqual(self.command("--version").stdout, f"video-diff {video_diff.__version__}\n")
        text = self.command("--help").stdout
        for word in ("OLD NEW", "--out", "--page", "--json", "--comment", "--no-pictures", "exit codes"):
            self.assertIn(word, text)

    def test_terminal_that_cannot_show_emoji(self):
        self.assertIn("Nothing got worse", self.command("old.mp4", "same.mp4", env={"PYTHONIOENCODING": "ascii"}).stdout)


class ForPrograms(CommandCase):
    def read(self, *words, code=0):
        done = self.command(*words, "--json", code=code)
        return json.loads(done.stdout)  # fails if anything else was printed

    def test_broken_video(self):
        data = self.read("old.mp4", "broken.mp4", "--page", "--comment", code=1)
        self.assertEqual((data["status"], data["exit_code"], data["out"]), ("fail", 1, "video-diff-out"))
        problem, = data["new_problems"]
        self.assertEqual((problem["id"], problem["level"]), ("black", "FAIL"))
        self.assertAlmostEqual(problem["times"][0][0], 2, delta=0.2)
        self.assertTrue(problem["fix"])
        self.assertEqual(data["old"], {"file": "old.mp4", "seconds": 5.0, "width": 320, "height": 568})
        for name in (*data["pictures"], data["page"], data["comment"]):
            self.assertTrue((self.out / name).is_file(), name)
        self.assertNotIn("\\u", data["verdict"])
        self.assertNotIn(str(self.work), json.dumps(data))
        saved = json.loads((self.out / "video-diff.json").read_text(encoding="utf-8"))
        self.assertEqual({**saved, "out": "video-diff-out"}, data)

    def test_every_other_status(self):
        self.assertEqual(self.read("old.mp4", "same.mp4")["status"], "ok")
        changed = self.read("old.mp4", "moved.mp4")
        self.assertEqual((changed["status"], changed["new_problems"], len(changed["moments"])), ("changed", [], 1))
        self.assertEqual(self.read("--new", "broken.mp4")["status"], "first_run")
        self.assertEqual(self.read("old.mp4", "nowhere.mp4", code=2)["status"], "error")
        ffmpeg("-i", self.work / "old.mp4", "-an", "-c", "copy", self.work / "mute.mp4")
        self.assertEqual(self.read("old.mp4", "mute.mp4", code=1)["new_problems"][0]["id"], "no_audio")
        ffmpeg("-i", self.work / "old.mp4", "-c:v", "copy", "-af", "volume=0:enable='between(t,1,3)'", "-c:a", "aac",
               self.work / "gap.mp4")
        self.assertEqual(self.read("old.mp4", "gap.mp4")["status"], "warn")


class CouldNotCheck(CommandCase):
    """Exit code 1 means "the video broke", so every other trouble has to be 2."""

    def refused(self, *words, says, env=None):
        done = self.command(*words, code=2, env=env)
        self.assertIn(says, done.stderr)
        self.assertEqual(done.stdout, "")

    def test_missing_or_damaged_files(self):
        (self.work / "junk.mp4").write_bytes(b"not a video")
        (self.work / "empty.mp4").touch()
        self.refused("old.mp4", "nowhere.mp4", says="new video: no file found named 'nowhere.mp4'. Did the render fail?")
        self.refused("old.mp4", "junk.mp4", says="new video: ffprobe could not read 'junk.mp4'")
        self.refused("old.mp4", "empty.mp4", says="'empty.mp4' is empty")
        # A mistyped OLD must never look like a clean result.
        self.refused("nowhere.mp4", "old.mp4", says="old video: no file found named 'nowhere.mp4'")
        self.refused("junk.mp4", "old.mp4", says="old video: ffprobe could not read 'junk.mp4'")

    def test_old_video_may_be_missing_when_you_say_so(self):
        for old in ("nowhere.mp4", "junk.mp4"):
            (self.work / "junk.mp4").write_bytes(b"not a video")
            self.assertIn("Nothing to compare with yet", self.command(old, "broken.mp4", "--old-optional").stdout)

    def test_same_file_twice(self):
        self.refused("old.mp4", self.work / "old.mp4", says="the same file")

    def test_wrong_arguments(self):
        for words, says in (((), "give two videos"), (("old.mp4",), "(1 given)"), (("a", "b", "c"), "(3 given)"),
                            (("old.mp4", "same.mp4", "--new", "x.mp4"), "not both"), (("--old", "old.mp4"), "give two videos"),
                            (("old.mp4", "same.mp4", "--pages"), "unrecognized")):
            with self.subTest(words):
                self.refused(*words, says=says)

    def test_no_ffmpeg(self):
        self.refused("old.mp4", "same.mp4", says="ffmpeg and ffprobe not found. Install ffmpeg", env={"PATH": ""})

    def test_results_folder_that_cannot_be_used(self):
        self.refused("old.mp4", "same.mp4", "--out", "old.mp4", says="results folder cannot be used")


if __name__ == "__main__":
    unittest.main()

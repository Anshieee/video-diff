"""Tests of the files around the code: the demo, the workflows and the instructions."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from video_diff import cli, report, tools  # noqa: E402

WORKFLOW = (REPO / ".github/workflows/check.yml").read_text(encoding="utf-8")


class Demo(unittest.TestCase):
    def test_the_broken_scene_is_caught(self):
        with tempfile.TemporaryDirectory() as folder:
            for scenes, name in (("scenes", "old"), ("scenes-broken", "new")):
                subprocess.run([sys.executable, str(REPO / "demo/render.py"), str(REPO / f"demo/{scenes}.json"),
                                f"{folder}/{name}.mp4"], check=True, capture_output=True)
            done = subprocess.run([sys.executable, "-m", "video_diff", f"{folder}/old.mp4", f"{folder}/new.mp4", "--json",
                                   "--out", f"{folder}/out"], cwd=REPO, capture_output=True, text=True)
        data = json.loads(done.stdout)
        self.assertEqual((done.returncode, [p["id"] for p in data["new_problems"]]), (1, ["black"]))
        self.assertEqual(data["new_problems"][0]["times"], [[5.0, 7.5]])


class Workflow(unittest.TestCase):
    def test_only_the_comment_job_can_write(self):
        check, comment = WORKFLOW.split("\n  comment:\n")
        self.assertIn("\npermissions: {}\n", check)
        self.assertNotIn(": write", check)
        self.assertIn("contents: write", comment)
        self.assertNotIn("actions/checkout", comment, "the job that can write must never get project code")

    def test_it_needs_one_repository(self):
        self.assertEqual(re.findall(r"^\s+repository: (.+)$", WORKFLOW, re.M), ["${{ job.workflow_repository }}"])
        self.assertNotIn("shorts-qa", WORKFLOW)

    def test_it_uses_options_that_exist(self):
        options = {name for action in cli.build_parser()._actions for name in action.option_strings}
        lines = "\n".join(line for line in WORKFLOW.splitlines() if "args=(" in line or "args+=(" in line)
        used = set(re.findall(r"--[a-z-]+", lines))
        self.assertTrue(used and used <= options, used - options)

    @unittest.skipIf(sys.platform == "win32", "the workflow runs on Linux")
    def test_the_comment_job_accepts_only_what_it_expects(self):
        script = textwrap.dedent(re.search(r"<<'PYTHON'\n(.*?)\n +PYTHON\n", WORKFLOW, re.S)[1])
        jpeg = b"\xff\xd8\xff" + bytes(100)

        def clean(**files):
            work = Path(tempfile.mkdtemp())
            self.addCleanup(shutil.rmtree, work)
            (work / "received").mkdir()
            for name, data in files.items():
                (work / "received" / name.replace("__", ".").replace("_", "-")).write_bytes(data)
            subprocess.run([sys.executable, "-I", "-"], input=script, text=True, cwd=work, check=True)
            return {path.name: path.read_bytes() for path in (work / "clean").iterdir()}

        good = f"{report.MARKER}\nfine @team".encode()
        kept = clean(comment__md=good, before_after_1__jpg=jpeg, before_after_2__jpg=b"<script>", other__sh=b"rm")
        self.assertEqual(sorted(kept), ["before-after-1.jpg", "comment.md"])
        self.assertEqual(kept["comment.md"], good.replace(b"@", b"&#64;"))
        self.assertIn(b"Could not check", clean(comment__md=b"buy now")["comment.md"])


class Instructions(unittest.TestCase):
    def test_commands_and_options_in_the_docs_exist(self):
        options = {name for action in cli.build_parser()._actions for name in action.option_strings}
        for name in ("README.md", "SKILL.md"):
            text = (REPO / name).read_text(encoding="utf-8")
            for line in re.findall(r"^(?:python3 -m video_diff|video-diff) .+$", text, re.M):
                self.assertLessEqual(set(re.findall(r"(?<!\S)--[a-z-]+", line)), options, f"{name}: {line}")

    def test_install_commands_match_the_readme(self):
        readme = (REPO / "README.md").read_text(encoding="utf-8")
        for words in tools.INSTALL_FFMPEG.values():
            self.assertIn(words.split(": ")[1], readme)

    def test_no_private_folder_names(self):
        listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=REPO, capture_output=True, text=True)
        if listed.returncode:
            self.skipTest("not a git repository")
        for name in listed.stdout.split("\n"):
            path = REPO / name
            if name and path.is_file() and path.suffix != ".jpg":
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"/(Users|home)/[a-z]", name)


if __name__ == "__main__":
    unittest.main()

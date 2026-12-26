"""Tests of the files around the code: the demo, the workflows and the instructions."""
import base64
import hashlib
import html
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
from video_diff import cli, compare, report, tools  # noqa: E402

WORKFLOWS = {path.name: path.read_text(encoding="utf-8") for path in sorted((REPO / ".github/workflows").glob("*.y*ml"))}
WORKFLOW = WORKFLOWS["check.yml"]
RECIPES = ("HyperFrames", "Remotion", "OpenMontage", "Manim")


def blocks(text, key):
    """Return [(indent, content)] for each `key:` in a workflow, with every line that belongs to it."""
    found, lines = [], text.split("\n")
    for number, line in enumerate(lines):
        match = re.match(rf"( *(?:- )?){key}:(.*)$", line)
        if match:
            indent, body = len(match[1]), [match[2]]
            for later in lines[number + 1:]:
                if later.strip() and len(later) - len(later.lstrip()) <= indent:
                    break
                body.append(later)
            found.append((indent, "\n".join(body).strip()))
    return found


def access(text):
    """Return the permissions in a block, without comments."""
    return re.findall(r"^\s*([a-z-]+: [a-z]+)", text, re.M)


def jobs(text):
    """Return {job name: its text}."""
    parts = re.split(r"^  ([a-z-]+):\n", text.split("\njobs:\n")[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def steps(job):
    """Return the text of each step in a job."""
    return re.split(r"^      - ", job.split("    steps:\n")[1], flags=re.M)[1:]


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
        # The README and SKILL.md show this very result, so they have to say what it really says.
        readme, skill = ((REPO / name).read_text(encoding="utf-8") for name in ("README.md", "SKILL.md"))
        problem, moment = data["new_problems"][0], data["moments"][0]
        self.assertIn(f"\u274c {data['verdict']}\n   Try: {problem['fix']}\n   Look at: 0:06.2 ({moment['title'].lower()})\n", readme)
        for part in (data["verdict"], problem["text"], moment["title"]):
            self.assertIn(json.dumps(part), skill)
        for field in data:
            self.assertRegex(skill, rf'"{field}"|`{field}`')

    def test_without_ffmpeg_it_says_so_in_one_line(self):
        done = subprocess.run([sys.executable, str(REPO / "demo/render.py")], env={**os.environ, "PATH": ""}, capture_output=True, text=True)
        self.assertEqual((1, "", 1), (done.returncode, done.stdout, done.stderr.count("\n")))
        self.assertIn("The demo needs ffmpeg. Get it with: brew install ffmpeg", done.stderr)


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


class Security(unittest.TestCase):
    """What keeps a stranger's pull request from doing harm. Read the comments in check.yml before changing these."""

    def test_the_helpers_see_what_they_should(self):
        self.assertEqual(blocks("  - run: a\n    env: b\n", "run"), [(4, "a")])
        self.assertEqual(blocks("  run: |\n    a\n\n    ${{ inputs.b }}\n  env: c\n", "run"), [(2, "|\n    a\n\n    ${{ inputs.b }}")])
        self.assertEqual(list(jobs(WORKFLOW)), ["check", "comment"])
        self.assertEqual({name: len(blocks(text, "run")) for name, text in WORKFLOWS.items()},
                         {name: text.count("run: ") for name, text in WORKFLOWS.items()})

    def test_no_values_are_pasted_into_shell_commands(self):
        # "${{ }}" is filled in before the shell starts, so a pull request title or an input could become a command.
        for name, text in WORKFLOWS.items():
            for _, script in blocks(text, "run"):
                self.assertNotIn("${{", script, f"{name}: pass it through env: instead")

    def test_every_job_has_only_the_access_it_needs(self):
        expected = {
            "check.yml": {"check": ["contents: read"], "comment": ["contents: write", "pull-requests: write"]},
            "tests.yml": {"test": ["contents: read"]},
            "video-diff.yml": {"video": ["contents: write", "pull-requests: write"]},  # the most check.yml may hand out
        }
        self.assertEqual(sorted(WORKFLOWS), sorted(expected))
        for name, text in WORKFLOWS.items():
            self.assertIn("\npermissions: {}\n", text, name)
            found = {job: [access(body) for _, body in blocks(part, "permissions")] for job, part in jobs(text).items()}
            self.assertEqual(found, {job: [rights] for job, rights in expected[name].items()}, name)

    def test_the_job_that_can_write_runs_nothing_from_the_pull_request(self):
        parts = jobs(WORKFLOW)
        self.assertNotRegex(parts["comment"], r"actions/checkout|SETUP|RENDER|\beval\b|bash -c")
        self.assertEqual(set(re.findall(r"inputs\.\w+", parts["comment"])), {"inputs.name"}, "only a name, and that is checked first")
        self.assertEqual(re.findall(r"uses: ([^@]+)@", parts["comment"]), ["actions/download-artifact"])
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", parts["comment"].split("steps:")[0])

    def test_the_token_reaches_only_the_steps_that_post(self):
        parts = jobs(WORKFLOW)
        self.assertNotRegex("".join(WORKFLOWS.values()), r"secrets[.:\[]")
        self.assertNotIn("github.token", parts["check"])
        with_token = [step.split("\n")[0] for step in steps(parts["comment"]) if "github.token" in step]
        self.assertEqual(with_token, ["name: Publish the pictures", "name: Create or update the comment"])
        self.assertEqual(parts["comment"].count("github.token"), len(with_token), "not for the whole job")

    def test_downloaded_code_never_keeps_the_token(self):
        for name, text in WORKFLOWS.items():
            for job in jobs(text).values():
                for step in steps(job) if "    steps:\n" in job else ():
                    if "actions/checkout@" in step:
                        self.assertIn("persist-credentials: false", step, name)

    def test_only_safe_events_start_a_workflow(self):
        for name, text in WORKFLOWS.items():
            events = text.split("\npermissions:")[0]
            self.assertNotRegex(events, r"pull_request_target|workflow_run|issue_comment", name)
        self.assertIn("if: github.event_name != 'pull_request'\n", steps(jobs(WORKFLOW)["check"])[0])
        self.assertIn("exit 1", steps(jobs(WORKFLOW)["check"])[0])
        self.assertIn("github.event_name == 'pull_request'", jobs(WORKFLOW)["comment"])

    def test_actions_are_pinned_to_a_commit(self):
        for name, text in WORKFLOWS.items():
            for used in re.findall(r"uses: (\S+)", text):
                if not used.startswith("kc975/video-diff/"):
                    self.assertRegex(used, r"@[0-9a-f]{40}$", name)

    def test_the_tests_try_the_same_ffmpeg_install(self):
        script = [[body for _, body in blocks(WORKFLOWS[name], "run") if "apt-get" in body] for name in ("check.yml", "tests.yml")]
        self.assertEqual(len(script[0]), 1)
        self.assertEqual(script[0], script[1])


class Instructions(unittest.TestCase):
    def test_the_recipes_are_complete_and_safe(self):
        readme = (REPO / "README.md").read_text(encoding="utf-8")
        inputs = set(re.findall(r"^      ([a-z]+):$", WORKFLOW.split("\npermissions:")[0], re.M))
        self.assertEqual(inputs, {"render", "video", "setup", "folder", "minutes", "name"})
        recipes = {tool: re.search(rf"<summary><b>{tool}</b>.*?```yaml\n(.*?)```", readme, re.S)[1] for tool in RECIPES}
        for tool, text in recipes.items():
            self.assertIn("\non: pull_request\npermissions: {}\n", text, tool)
            self.assertIn("uses: kc975/video-diff/.github/workflows/check.yml@", text, tool)
            self.assertEqual(access(blocks(text, "permissions")[1][1]), ["contents: write", "pull-requests: write"], tool)
            given = set(re.findall(r"^      ([a-z]+):", text.split("    with:\n")[1], re.M))
            self.assertTrue({"render", "video"} <= given <= inputs, (tool, given))
        self.assertEqual(len(recipes), len(re.findall("```yaml", readme)))

    def test_the_check_is_always_one_exact_version(self):
        """It gets write access, so a recipe must never use a branch, which can change after someone read it."""
        texts = (REPO / "README.md").read_text(encoding="utf-8"), WORKFLOWS["video-diff.yml"], (REPO / "docs/showcase.html").read_text(encoding="utf-8")
        versions = [version for text in texts for version in re.findall(r"uses: kc975/video-diff/\S+@(\S+)", text)]
        self.assertEqual((len(RECIPES) + 2, 1), (len(versions), len(set(versions))))
        self.assertRegex(versions[0], r"^[0-9a-f]{40}$")
        git = ["git", "-C", str(REPO)]
        if (REPO / ".git").exists() and shutil.which("git") and subprocess.run(
                [*git, "rev-parse", "--is-shallow-repository"], capture_output=True, text=True).stdout.strip() == "false":
            self.assertEqual("commit", subprocess.run([*git, "cat-file", "-t", versions[0]], capture_output=True, text=True).stdout.strip(), "there is no such version")
            self.assertEqual(0, subprocess.run([*git, "merge-base", "--is-ancestor", versions[0], "HEAD"]).returncode, "it is not part of this branch")
            changed = subprocess.run([*git, "diff", "--name-only", versions[0], "HEAD", "--", ".github/workflows/check.yml", "video_diff"],
                                     capture_output=True, text=True, check=True).stdout.split()
            self.assertEqual([], changed, "the recipes still run the old code: move them to the commit that changed it (see CONTRIBUTING.md)")

    def test_every_picture_in_the_docs_exists_and_is_used(self):
        texts = [(REPO / "README.md", (REPO / "README.md").read_text(encoding="utf-8"), r"!\[[^\]]+\]\(([^)]+)\)"),
                 (REPO / "docs/showcase.html", (REPO / "docs/showcase.html").read_text(encoding="utf-8"), r'<img[^>]* src="([^"]+)" [^>]*alt="[^"]+')]
        used = {(path.parent / name).resolve() for path, text, pattern in texts for name in re.findall(pattern, text)}
        self.assertEqual(sorted((REPO / "docs").resolve().glob("*.jpg")), sorted(used))
        self.assertEqual(3, len(used))

    def test_the_showcase_loads_nothing_from_elsewhere(self):
        text = (REPO / "docs/showcase.html").read_text(encoding="utf-8")
        policy = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', text)[1]
        self.assertTrue(policy.startswith("default-src 'none'; img-src 'self'; "), policy)
        for tag in ("style", "script"):
            body, = re.findall(rf"<{tag}>(.*?)</{tag}>", text, re.S)
            self.assertIn(f"{tag}-src 'sha256-{base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()}'", policy, "or the browser drops it")
        self.assertNotRegex(text, r"""<(?:link|iframe|object|embed|base|form)\b|@import|url\(|\son\w+=|\sstyle=|(?:src|srcset|data)=["']?(?:\w+:|//)""")
        self.assertEqual([], [link for link in re.findall(r'href="([^"]+)"', text)
                              if not link.startswith(("https://github.com/kc975/video-diff", "https://docs.astral.sh/uv/"))])

    def test_the_showcase_has_what_the_tool_says_now(self):
        """The page is made by demo/showcase.py. Run that again if the fields of the JSON changed."""
        text = (REPO / "docs/showcase.html").read_text(encoding="utf-8")
        shown = [json.loads(html.unescape(re.sub(r"</?span[^>]*>", "", each)))
                 for each in re.findall(r'<pre class="data"[^>]*><code>(.*?)</code>', text, re.S)]
        self.assertEqual([("fail", ["black"]), ("changed", []), ("changed", []), ("fail", ["no_audio"])],
                         [(each["status"], [problem["id"] for problem in each["new_problems"]]) for each in shown])
        fields = list(report.summary({**compare.could_not_check("x"), "moments": []}, None, None, [], None, None))
        for each in shown:
            self.assertEqual((fields, video_diff.__version__), (list(each), each["video_diff"]))

    def test_nothing_is_left_to_do_in_the_docs(self):
        for name in ("README.md", "SKILL.md"):
            self.assertNotRegex((REPO / name).read_text(encoding="utf-8"), r"TODO|TBD|FIXME", name)

    def test_the_skill_covers_the_same_tools_and_every_status(self):
        skill = (REPO / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("video-diff old.mp4 new.mp4 --json --page", skill)
        for word in (*RECIPES, cli.RESULT, "`ok`", "`changed`", "`warn`", "`fail`", "`first_run`", "`error`"):
            self.assertIn(word, skill)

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

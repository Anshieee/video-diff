"""Tests of the page in a real browser without a window. They are skipped if there is no Chrome.

Set CHROME to the program to use if it is not found.
"""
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
from tests.test_length_change import TALL, LengthCase  # noqa: E402
from tests.test_scene_align import CHART, END, INTRO, QUOTE, STORY, TITLE, scene  # noqa: E402

NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "microsoft-edge")
CHROME = os.environ.get("CHROME") or next(filter(None, map(shutil.which, NAMES)), None) or next(
    (path for path in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",) if os.path.exists(path)), None)
LAPTOPS = ((1366, 650), (1440, 800), (1280, 665))
PHONE = (390, 700)

# Runs inside a copy of the page. It goes to each flagged moment and tells the page around it where everything is.
PROBE = """
const wait = ms => new Promise(done => setTimeout(done, ms))
const all = query => [...document.querySelectorAll(query)]
const spot = element => { const r = element.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom] }
async function until(ready) { for (let n = 0; n < 100 && !ready(); n++) await wait(50) }
addEventListener("load", async () => {
  const videos = all("video"), steps = []
  await until(() => videos.every(v => v.readyState > 1 || v.error))
  document.querySelector("[data-view=split]").click()
  for (const pin of all(".pin")) {
    pin.click()
    await until(() => videos.every(v => !v.seeking))
    steps.push({ labels: all("figcaption").map(spot), words: all("figcaption").map(c => c.innerText.replace(/\\s+/g, " ").trim()),
      figures: all("figure").map(spot), times: videos.map(v => v.currentTime), absent: all("figure").map(f => f.classList.contains("absent")) })
  }
  parent.postMessage({ size: [innerWidth, innerHeight], wide: document.documentElement.scrollWidth, split: !!document.querySelector(".split"),
    plays: videos.every(v => v.readyState > 1), steps }, "*")
})
"""
AROUND = """<!DOCTYPE html><body style="margin:0"><pre id="found"></pre><script>
addEventListener("message", event => { document.getElementById("found").textContent = JSON.stringify(event.data) })
</script><iframe src="%s" width="%d" height="%d" style="border:0"></iframe></body>"""


def browse(page, *words):
    """Open this file without a window, in a new profile. Return (the document afterwards, what was logged)."""
    with tempfile.TemporaryDirectory() as profile:
        done = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--mute-audio", "--no-sandbox",
                               f"--user-data-dir={profile}", "--window-size=1600,1100", "--enable-logging=stderr", "--v=0",
                               "--timeout=15000", "--virtual-time-budget=20000", *words, "--dump-dom", page.as_uri()],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    return done.stdout, [line for line in done.stderr.splitlines() if ":CONSOLE" in line]


def overlap(a, b):
    """How many pixels two boxes share across, if they also share some down."""
    across, down = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return max(0, across) if down > 0 else 0


@unittest.skipUnless(CHROME, "needs Chrome")
class InBrowser(LengthCase):
    def measure(self, size):
        """Open a copy of the last page in a frame of exactly this size, and return what PROBE found."""
        text = (self.out / "before-after.html").read_text(encoding="utf-8")
        text, count = re.subn(r'<meta http-equiv="Content-Security-Policy"[^>]*>', "", text)  # it would stop the probe
        self.assertEqual(1, count)
        (self.out / "probe.html").write_text(text.replace("</body>", f"<script>{PROBE}</script></body>"), encoding="utf-8")
        (self.out / "around.html").write_text(AROUND % ("probe.html", *size), encoding="utf-8")
        document, _ = browse(self.out / "around.html")
        found = json.loads(html.unescape(re.search(r'<pre id="found">(.*?)</pre>', document, re.S)[1]) or "{}")
        self.assertEqual((list(size), True), (found.get("size"), found.get("split")))
        self.assertTrue(found["steps"])
        return found

    def assert_labels_fit(self, found, size):
        for step in found["steps"]:
            before, after = step["labels"]
            self.assertEqual(0, overlap(before, after), f"the labels cover each other at {size}: {step['words']}")
            for label, figure in zip(step["labels"], step["figures"]):
                self.assertTrue(figure[0] <= label[0] and figure[1] <= label[1] and label[2] <= figure[2] and label[3] <= figure[3],
                                f"a label sticks out of the video at {size}: {label} {figure}")
            self.assertTrue(step["words"][0].startswith("BEFORE") and step["words"][1].startswith("AFTER"), step["words"])
        self.assertLessEqual(found["wide"], size[0], "the page scrolls sideways")

    def test_labels_never_overlap_in_split_view(self):
        self.compare(self.with_sound(STORY, size=TALL), self.with_sound([INTRO] + STORY[:2] + [self.edited(), END], size=TALL))
        for size in (*LAPTOPS, PHONE):
            with self.subTest(size):
                found = self.measure(size)
                self.assert_labels_fit(found, size)
                self.assertTrue(any(re.search(r"\d:\d\d\.\d\d", words) for step in found["steps"] for words in step["words"]))
        self.compare(self.with_sound(STORY), self.with_sound([INTRO] + STORY))  # wide videos have room for both in one row
        found = self.measure(LAPTOPS[0])
        self.assert_labels_fit(found, LAPTOPS[0])
        before, after = found["steps"][0]["labels"]
        self.assertEqual(before[1], after[1])

    def test_a_black_scene_after_an_intro_opens_next_to_the_scene_it_was(self):
        self.compare(self.with_sound(STORY, size=TALL), self.with_sound([INTRO, TITLE, scene("black", 3), QUOTE, END], size=TALL), code=1)
        _, logged = browse(self.out / "before-after.html")  # the page itself, with its policy
        self.assertEqual([], logged)
        found = self.measure(LAPTOPS[0])
        self.assert_labels_fit(found, LAPTOPS[0])
        if found["plays"]:  # Chromium can come without H.264
            step, = found["steps"]
            self.assertAlmostEqual(4, step["times"][0], delta=0.1, msg="CHART was from 2.5 to 5.5")
            self.assertAlmostEqual(6, step["times"][1], delta=0.1)
            self.assertEqual([False, False], step["absent"])

    @staticmethod
    def edited():
        return CHART[0], CHART[1], CHART[2] + ("drawbox=x=20:y=20:w=120:h=60:color=0xFF3030:t=fill",)


if __name__ == "__main__":
    unittest.main()

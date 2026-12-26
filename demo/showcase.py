#!/usr/bin/env python3
"""Make docs/showcase.html and the pictures next to it, from the demo videos and what video-diff really says about them.

Usage: python3 demo/showcase.py
Nothing on the page is typed in by hand: the pictures, the comments and the JSON are copied from four real runs. So run this
again after changing what video-diff prints, and look at the page before you commit it.
"""
import array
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
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DOCS = REPO / "docs"
sys.path[:0] = [str(REPO), str(HERE)]
from render import ffmpeg, render  # noqa: E402
from video_diff.pictures import FONT  # noqa: E402

PROJECT = "https://github.com/kc975/video-diff"
PLAY = "\n".join("#" * wide + "." * (10 - wide) for wide in (2, 4, 6, 8, 10, 10, 8, 6, 4, 2)) + "\n"
INTRO = {"asset": "assets/play.txt", "background": ["#10243f", "#1c4f73"], "color": "#ffffff", "accent": "#5ad1ff"}


# ---------------------------------------------------------------- the videos

def project(folder, **assets):
    """A copy of the demo project, with other drawings in some of its files."""
    folder.mkdir(parents=True)
    shutil.copytree(HERE / "assets", folder / "assets")
    for name, change in assets.items():
        path = folder / "assets" / f"{name}.txt"
        text = path.read_text()
        path.write_text(change(text))
        if path.read_text() == text:
            raise SystemExit(f"{name}.txt no longer has the part that this example changes")
    return folder


def video(folder, name="scenes", **settings):
    """Render this project the way its owner would, and return the path of the video."""
    config = folder / "scenes.json"
    config.write_text(json.dumps({**json.loads((HERE / f"{name}.json").read_text()), **settings}))
    render(config, folder / "video.mp4")
    return folder / "video.mp4"


def videos(work):
    """Return {example: (old video, new video)}."""
    old = video(project(work / "old"))
    # The last two rows of the rocket are its flames
    edited = video(project(work / "edit", rocket=lambda text: "".join(re.sub(r"\+", ".", row) if n > 10 else row
                                                                      for n, row in enumerate(text.splitlines(True)))))
    changed = video(project(work / "heart", heart=lambda text: text.replace("+", "#")))
    opening = project(work / "intro")
    (opening / "assets/play.txt").write_text(PLAY)
    intro = video(opening, scenes=[INTRO], scene_seconds=2)
    longer = work / "longer.mp4"
    ffmpeg("-i", intro, "-i", changed, "-filter_complex", "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]", "-map", "[v]", "-map", "[a]",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", longer)
    silent = project(work / "silent")
    (silent / "assets/melody.txt").unlink()
    return {"black": (old, video(project(work / "black"), "scenes-broken")), "edit": (old, edited), "length": (old, longer),
            "sound": (old, video(silent))}


def compare(work, name, old, new):
    """Run the command on two videos called old.mp4 and new.mp4. Return its results folder and what it saved as JSON."""
    folder = work / "runs" / name
    folder.mkdir(parents=True)
    for source, target in ((old, "old.mp4"), (new, "new.mp4")):
        shutil.copy(source, folder / target)
    subprocess.run([sys.executable, "-m", "video_diff", "old.mp4", "new.mp4", "--comment"], cwd=folder,
                   env={**os.environ, "PYTHONPATH": str(REPO)}, stdout=subprocess.DEVNULL)
    out = folder / "video-diff-out"
    return out, (out / "video-diff.json").read_text(encoding="utf-8").strip()


# ---------------------------------------------------------------- drawing

LETTERS = {**FONT, "?": "0E110102040004"}


def pixel_words(text, wide=None):
    """These words as an SVG, in the letters that video-diff puts on its pictures. `wide` leaves room for this many letters."""
    dots = "".join(f"M{x * 6 + column} {y}h1v1h-1z" for x, letter in enumerate(text.upper())
                   for y, bits in enumerate(bytes.fromhex(LETTERS[letter])) for column in range(5) if bits & (16 >> column))
    return f'<svg viewBox="0 0 {(wide or len(text)) * 6 - 1} 7" aria-hidden="true"><path d="{dots}"/></svg>'


def sound_drawing(path, bars=96):
    """How loud the old video is from start to end, as an SVG, above an empty line for the new one."""
    data = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                          capture_output=True, check=True).stdout
    samples = array.array("h", data[:len(data) // 2 * 2])
    size = len(samples) // bars
    peaks = [max(map(abs, samples[n * size:(n + 1) * size])) for n in range(bars)]
    heights = [max(round(76 * peak / max(peaks)), 2) for peak in peaks]
    wave = "".join(f"M{n * 8 + 1} {45 - height / 2:g}h5v{height}h-5z" for n, height in enumerate(heights))
    return (f'<div class="sound" role="img" aria-label="Sound of both videos. The old one plays a tune from start to end. The new one has none.">'
            f'<p>Before</p><svg viewBox="0 0 {bars * 8} 90"><path d="{wave}"/></svg>'
            f'<p>After</p><svg viewBox="0 0 {bars * 8} 90" class="none"><path d="M0 44h{bars * 8}v2h-{bars * 8}z"/></svg></div>')


def coloured(text):
    """JSON as HTML, with its names and values told apart."""
    def paint(found):
        name, words, other = found.groups()
        kind, value = ("name", name) if name else ("words", words) if words else ("other", other)
        return f'<span class="{kind}">{html.escape(value, quote=False)}</span>'
    return re.sub(r'("(?:[^"\\]|\\.)*")(?=:)|("(?:[^"\\]|\\.)*")|\b(true|false|null|-?\d+(?:\.\d+)?)\b', paint, text)


# ---------------------------------------------------------------- the comment

def inline(text):
    """The few kinds of Markdown that a comment has inside a line. report.py has already made < and & harmless."""
    text = re.sub(r"(?<!\\)\*\*(.+?)(?<!\\)\*\*", r"<b>\1</b>", text)
    return re.sub(r"\\([^\w\s])", r"\1", text)


def rendered(comment, picture):
    """comment.md as HTML, about the way GitHub shows it. `picture` turns the name and description of a picture into HTML."""
    parts, rows, items = [], [], []

    def close():
        if rows:
            head, _, *body = [[inline(cell.strip()) for cell in re.split(r"(?<!\\)\|", row)[1:-1]] for row in rows]
            parts.append("<div class=\"table\"><table><tr>" + "".join(f"<th>{cell}</th>" for cell in head) + "</tr>"
                         + "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in body) + "</table></div>")
        if items:
            parts.append("<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>")
        rows.clear(), items.clear()

    for line in comment.splitlines()[1:]:  # the first one is a hidden mark
        shown = re.fullmatch(r"!\[(.*)\]\((.*)\)", line)
        if line.startswith("| ") or line.startswith("|-"):
            rows.append(line)
        elif line.startswith("- "):
            items.append(inline(line[2:]))
        else:
            close()
            if shown:
                parts.append(picture(shown[2], shown[1]))
            elif line.startswith("### "):
                parts.append(f"<h4>{inline(line[4:])}</h4>")
            elif line.startswith(("<details>", "</details>")):
                parts.append(line)
            elif line:
                parts.append(f"<p>{inline(line)}</p>")
    close()
    return "\n".join(parts)


# ---------------------------------------------------------------- the page

EXAMPLES = {  # name: (what to call it, what happened in the code)
    "black": ("A scene went black", "Someone renamed <code>heart.txt</code>, and the scene that uses it kept the old name. The render still finished without an error."),
    "edit": ("A small part changed", "The rocket lost its flames. That may be on purpose, so nothing fails. A yellow box shows where to look."),
    "length": ("An intro moved everything", "A new intro of 2 seconds moved every scene after it, and the heart lost its shine. The scenes are lined up first, "
                                            "so the other five are not reported."),
    "sound": ("The sound is gone", "The music file is missing. Every frame is still the same, so watching it on mute would not tell you."),
}

STYLE = """
:root { color-scheme: dark; --night: #15132e; --deep: #0e0c22; --plum: #221f45; --line: #3b3769; --text: #eceaf8; --soft: #aca8cf;
  --box: #ffd60a; --fail: #ff7d86; --look: #6fd8f2; --code: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace }
* { box-sizing: border-box }
[hidden] { display: none !important }
html { scroll-behavior: smooth }
body { margin: 0; background: var(--night); color: var(--text); font: 16px/1.55 "Avenir Next", Avenir, "Segoe UI Variable Text", "Segoe UI", "Noto Sans", sans-serif }
body > * { max-width: 1240px; margin-inline: auto; padding-inline: 28px }
a { color: inherit; text-underline-offset: 3px } p { margin: 0 }
:focus-visible { outline: 3px solid var(--look); outline-offset: 3px }
code, pre { font-family: var(--code) } code { font-size: .9em }
.bar { display: flex; justify-content: space-between; gap: 16px; padding-block: 20px; font-weight: 600 }
.hero { padding-block: 40px 34px }
h1 { margin: 0 0 22px } h1 svg { display: block; width: min(100%, 820px); fill: var(--text) }
h1 .narrow { display: none } h1 .narrow svg + svg { margin-top: 5% } .hero p { max-width: 62ch; font-size: 19px; color: var(--soft) }

.picker { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px }
.picker button { font: inherit; text-align: left; color: var(--soft); background: var(--plum); border: 0; padding: 14px 16px 13px; cursor: pointer;
  display: flex; flex-direction: column; gap: 2px; justify-content: space-between }
.picker button:hover { color: var(--text) } .picker b { font-weight: 600; font-size: 17px; line-height: 1.3; color: var(--text) }
.picker [aria-selected=true] { box-shadow: 0 0 0 3px var(--deep), 0 0 0 7px var(--box), 0 0 0 10px var(--deep) }  /* the box video-diff draws */
.fails { color: var(--fail) } .looks { color: var(--look) }

.example { padding-block: 34px 8px } .example > h2 { font-size: 26px; line-height: 1.25; margin: 0 0 6px; font-weight: 600 }
.example > p { max-width: 74ch; color: var(--soft) }
.sides { display: grid; grid-template-columns: minmax(0, 5fr) minmax(0, 6fr); gap: 28px; margin-top: 24px; align-items: start }
.shown { margin: 0 } .shown img { display: block; width: 100%; height: auto; background: #202226 }
figcaption { margin-top: 10px; font-size: 14.5px; color: var(--soft) }
.wide .sides { grid-template-columns: minmax(0, 1fr) } .wide .answer { max-width: 820px }
.sound { background: var(--deep); padding: 22px 24px 26px } .sound p { font-weight: 600; margin-bottom: 6px } .sound svg { display: block; width: 100%; fill: var(--look) }
.sound svg + p { margin-top: 18px } .sound .none { fill: var(--fail) }

.answer h3 { font-size: 17px; font-weight: 600; margin: 0 0 10px } .js .answer h3 { display: none }
.answer > div + div { margin-top: 24px } .js .answer > div + div { margin-top: 0 }
.kinds { display: none; gap: 24px; margin-bottom: 14px } .js .kinds { display: flex }
.kinds button { font: inherit; font-weight: 600; color: var(--soft); background: none; border: 0; border-bottom: 3px solid transparent; padding: 4px 0 6px; cursor: pointer }
.kinds button:hover { color: var(--text) } .kinds [aria-selected=true] { color: var(--text); border-color: var(--text) }
.comment, pre { background: var(--deep); border: 1px solid var(--line); border-radius: 6px }
.comment { overflow-wrap: anywhere } .comment > p:first-child { padding: 10px 18px; border-bottom: 1px solid var(--line); color: var(--soft); font-size: 14.5px }
.body { padding: 16px 18px 18px; display: grid; gap: 14px; grid-template-columns: minmax(0, 1fr) } .body h4 { font-size: 19px; line-height: 1.35; margin: 0; padding-bottom: 8px; border-bottom: 1px solid var(--line) }
.body ul { margin: 0; padding-left: 22px } .body img { display: block; width: min(100%, 300px); height: auto }
.body .half { aspect-ratio: 1; object-fit: cover; object-position: left } .body .half.second { object-position: right }
summary { cursor: pointer } details > * + * { margin-top: 12px } .table { overflow-x: auto; overflow-wrap: normal }
table { border-collapse: collapse; font-size: 14.5px } th, td { border: 1px solid var(--line); padding: 5px 11px; text-align: left; vertical-align: top }
pre { margin: 0; padding: 16px 18px; font-size: 13.5px; line-height: 1.6; overflow: auto } pre.data { max-height: 560px }
.name { color: #b9b2ff } .words { color: #9fe3c0 } .other { color: #ffc48a }

.run { margin-top: 44px; padding-block: 40px 48px } .run > h2 { font-size: 26px; line-height: 1.25; margin: 0 0 22px; font-weight: 600 }
.ways { display: grid; grid-template-columns: minmax(0, 5fr) minmax(0, 6fr); gap: 28px; align-items: start }
.ways h3 { font-size: 17px; margin: 0 0 4px; font-weight: 600 } .ways p { color: var(--soft); margin-bottom: 14px }
.copy button { display: none; margin-top: 10px; font: inherit; font-weight: 600; color: var(--deep); background: var(--text); border: 0; border-radius: 4px;
  padding: 6px 16px; cursor: pointer }
.js .copy button { display: block } .copy button:hover { background: #fff } .copy + p { margin: 16px 0 0 }
.copy pre { white-space: pre-wrap; overflow-wrap: anywhere }
footer { padding-block: 24px 48px; color: var(--soft); font-size: 14.5px } footer p { max-width: 80ch }
@media (max-width: 860px) { .sides, .ways { grid-template-columns: minmax(0, 1fr) } .picker { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px } }
@media (max-width: 560px) { body > * { padding-inline: 18px } .hero { padding-block: 22px 28px } .hero p { font-size: 17px } h1 .narrow { display: block } h1 .broad { display: none }
  .picker b { font-size: 16px } .picker button { padding: 12px } .example > h2, .run > h2 { font-size: 23px } }
@media (prefers-reduced-motion: reduce) { html { scroll-behavior: auto } }
"""

SCRIPT = """
"use strict"
const all = (query, inside = document) => [...inside.querySelectorAll(query)]
document.documentElement.classList.add("js")

// One row of tabs. The arrow keys go to the next one, as in any other row of tabs.
function choose(tabs, wanted) {
  for (const tab of tabs) {
    const on = tab === wanted
    tab.setAttribute("aria-selected", on)
    tab.tabIndex = on ? 0 : -1
    document.getElementById(tab.getAttribute("aria-controls")).hidden = !on
  }
}
function tabs(list, picked) {
  const each = all("[role=tab]", list)
  each.forEach((tab, number) => {
    tab.addEventListener("click", () => picked(tab))
    tab.addEventListener("keydown", event => {
      const next = { ArrowRight: number + 1, ArrowLeft: number - 1, Home: 0, End: each.length - 1 }[event.key]
      if (next === undefined) return
      event.preventDefault()
      const other = each[(next + each.length) % each.length]
      picked(other)
      other.focus()
    })
  })
  return each
}
const picker = document.querySelector(".picker")
const examples = tabs(picker, tab => { choose(examples, tab); history.replaceState(null, "", "#" + tab.dataset.name) })
const open = () => choose(examples, examples.find(tab => "#" + tab.dataset.name === location.hash) || examples[0])
picker.hidden = false
open()
addEventListener("hashchange", open)

// Someone who wants to see the JSON wants it for every example
const kinds = all(".kinds").map(list => tabs(list, tab => kinds.forEach(row => choose(row, row.find(other => other.dataset.kind === tab.dataset.kind)))))
kinds.forEach(row => choose(row, row[0]))

for (const button of all(".copy button")) button.addEventListener("click", async () => {
  const code = button.parentElement.querySelector("code")
  try {
    await navigator.clipboard.writeText(code.textContent)
    button.textContent = "Copied"
  } catch {
    getSelection().selectAllChildren(code)
    button.textContent = "Selected"
  }
  setTimeout(() => { button.textContent = "Copy" }, 1600)
})
"""

ACTION = """name: Video diff
on: pull_request
permissions: {}
jobs:
  video:
    permissions: { contents: write, pull-requests: write }
    uses: kc975/video-diff/.github/workflows/check.yml@PIN
    with:
      render: npm ci && npx remotion render MyComp out/video.mp4
      video: out/video.mp4"""


def digest(text):
    return f"'sha256-{base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()}'"


def example_html(name, comment, data, picture):
    title, story = EXAMPLES[name]
    result = json.loads(data)
    names = [f"example-{name}.jpg"] * len(result["pictures"])

    def in_comment(file, words):
        number = result["pictures"].index(file)
        part = "" if len(names) == 1 else f' class="half{" second" if number else ""}"'
        return f'<img{part} src="{names[number]}" alt="{html.escape(html.unescape(words))}">'

    comment = rendered(comment, in_comment)
    return f"""<section class="example{' wide' if len(names) > 1 else ''}" id="example-{name}" role="tabpanel" aria-labelledby="tab-{name}">
<h2>{html.escape(result['verdict'])}</h2>
<p>{story}</p>
<div class="sides">
{picture}
<div class="answer">
<div class="kinds" role="tablist" aria-label="What video-diff saved"><button role="tab" id="{name}-t1" aria-controls="{name}-comment" data-kind="comment">On the pull request</button>\
<button role="tab" id="{name}-t2" aria-controls="{name}-json" data-kind="json">For coding agents</button></div>
<div id="{name}-comment" role="tabpanel" aria-labelledby="{name}-t1"><h3>On the pull request</h3>
<div class="comment"><p>comment.md, about the way GitHub shows it</p><div class="body">
{comment}
</div></div></div>
<div id="{name}-json" role="tabpanel" aria-labelledby="{name}-t2"><h3>For coding agents</h3>
<pre class="data" tabindex="0" aria-label="video-diff.json"><code>{coloured(data)}</code></pre></div>
</div></div></section>"""


def picker_html(results):
    buttons = []
    for name, (title, _) in EXAMPLES.items():
        fails = json.loads(results[name][1])["status"] == "fail"
        buttons.append(f'<button role="tab" id="tab-{name}" aria-controls="example-{name}" data-name="{name}"><b>{title}</b>'
                       f'<span class="{"fails" if fails else "looks"}">{"Fails the check" if fails else "Asks you to look"}</span></button>')
    return "\n".join(buttons)


def page(results, pictures, pin):
    sections = "\n".join(example_html(name, (out / "comment.md").read_text(encoding="utf-8"), data, pictures[name])
                         for name, (out, data) in results.items())
    policy = (f"default-src 'none'; img-src 'self'; style-src {digest(STYLE)}; script-src {digest(SCRIPT)}; base-uri 'none'; form-action 'none'")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<title>video-diff: see what broke in your video</title>
<meta name="description" content="Four real before/after comparisons of a video, with the pull request comment and the JSON that video-diff made.">
<style>{STYLE}</style></head><body>
<!-- Made by demo/showcase.py. Change that file, not this one. -->
<header class="bar"><span>video-diff</span><a href="{PROJECT}">Code and install guide</a></header>
<div class="hero"><h1 aria-label="Did the video break?"><span class="broad">{pixel_words("Did the video break?")}</span>\
<span class="narrow">{pixel_words("Did the")}{pixel_words("video", 7)}{pixel_words("break?", 7)}</span></h1>
<p>You changed the code that makes a video. video-diff compares the render from before with the one from after, and tells you what got worse. \
Pick a change to see what it said.</p></div>
<div class="picker" role="tablist" aria-label="Examples" hidden>
{picker_html(results)}
</div>
<main>
{sections}
</main>
<section class="run"><h2>Run it on your own video</h2>
<div class="ways"><div><h3>On your computer</h3><p>It needs Python 3.9 or newer and ffmpeg. Nothing is uploaded.</p>
<div class="copy"><pre tabindex="0" aria-label="Command"><code>uvx --from git+{PROJECT} video-diff old.mp4 new.mp4 --page</code></pre><button>Copy</button></div>
<p>This uses <a href="https://docs.astral.sh/uv/">uv</a>. The <a href="{PROJECT}#install">install guide</a> has pipx and pip too. \
<code>--page</code> also saves a page that plays both videos in step.</p></div>
<div><h3>On every pull request</h3><p>Save this as <code>.github/workflows/video-diff.yml</code>, and put your own render command and video in the last two lines.</p>
<div class="copy"><pre tabindex="0" aria-label="Workflow"><code>{html.escape(ACTION.replace("PIN", pin), quote=False)}</code></pre><button>Copy</button></div>
<p>There are <a href="{PROJECT}#check-every-pull-request">recipes for HyperFrames, Remotion, OpenMontage and Manim</a>. They have not run on GitHub's own machines yet, \
so try yours on one pull request first.</p></div></div></section>
<footer><p>The videos come from the small demo in the project. The pictures, comments and JSON are exactly what video-diff made of them, except for the drawing of the sound. \
It finds technical breakage. It can't tell that a caption is wrong, so <a href="{PROJECT}#honest-limits">read what it misses</a>.</p></footer>
<script>{SCRIPT}</script></body></html>
"""


def main():
    pin = re.search(r"check\.yml@([0-9a-f]{40})", (REPO / "README.md").read_text(encoding="utf-8"))[1]
    DOCS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        made = videos(work)
        results = {name: compare(work, name, *pair) for name, pair in made.items()}
        pictures = {}
        for name, (out, data) in results.items():
            found = json.loads(data)["pictures"]
            if not found:
                pictures[name] = (f'<figure class="shown">{sound_drawing(made[name][0])}<figcaption>There is no picture to compare, because every frame is the same. '
                                  "This drawing shows how loud each video is, and was made for this page.</figcaption></figure>")
                continue
            target = DOCS / f"example-{name}.jpg"
            if len(found) == 1:
                shutil.copy(out / found[0], target)
            else:  # next to each other in one file
                inputs = [word for file in found for word in ("-i", out / file)]
                ffmpeg(*inputs, "-filter_complex", f"hstack=inputs={len(found)}", "-frames:v", "1", "-q:v", "3", "-update", "1", target)
            words = re.findall(r"!\[(.*?)\]\(", (out / "comment.md").read_text(encoding="utf-8"))
            size = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "json", str(target)],
                                             capture_output=True, text=True, check=True).stdout)["streams"][0]
            pictures[name] = (f'<figure class="shown"><img src="{target.name}" width="{size["width"]}" height="{size["height"]}" alt="{html.escape(". ".join(words))}">'
                              f"<figcaption>The {'picture' if len(found) == 1 else f'{len(found)} pictures'} that video-diff made, with the time in each video.</figcaption></figure>")
        (DOCS / "showcase.html").write_text(page(results, pictures, pin), encoding="utf-8")
        for name, (_, data) in results.items():
            print(f"{name}: {json.loads(data)['verdict']}")


if __name__ == "__main__":
    main()

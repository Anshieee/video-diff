"""Write the results: Markdown for a pull request, a page for a browser, JSON for programs, text for a terminal."""
import html
import os
import re
from urllib.parse import quote

from . import __version__
from .words import FIXES, clock, printable, sentence

MARKER = "<!-- video-diff -->"  # .github/workflows/check.yml finds its own comment by this
ICON = {"FAIL": "\u274c", "WARN": "\u26a0\ufe0f"}
VERDICT_ICON = {"ok": "\u2705", "changed": "\U0001f440", "warn": ICON["WARN"], "fail": ICON["FAIL"],
                "first_run": "\u2139\ufe0f", "error": ICON["FAIL"]}
BOX_NOTE = "If only a small part changed, a yellow box marks it."


def headline(result):
    return f"{VERDICT_ICON[result['status']]} {result['verdict']}"


def told_twice(result):
    """True if the headline already names the only problem, so only its fix is worth adding."""
    return len(result["groups"]["new"]) == 1 and result["status"] != "first_run"


# ---------------------------------------------------------------- Markdown

def safe(text):
    """Make untrusted text (file names, error messages) harmless inside Markdown."""
    text = printable(text)[:1000]
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"([\\`*_\[\]()|~!])", r"\\\1", text)
    text = re.sub(r"(?<!&)#", "&#35;", text)
    return text.replace("@", "&#64;").replace("://", "&#58;//")


def item(problem):
    fix = FIXES.get(problem["id"])
    text = sentence(problem)
    return f"- {ICON[problem['level']]} **{safe(text[0].upper() + text[1:])}**" + (f". {fix}" if fix else "")


def plain_list(title, problems):
    if not problems:
        return []
    return [f"**{title}**", ""] + [f"- {ICON[p['level']]} {safe(sentence(p))}" for p in problems] + [""]


def checks_table(old, new):
    before = {c["id"]: c for c in old["checks"]} if old else {}
    head = "| Check | Before | After | What was measured (after) |" if old else "| Check | Result | What was measured |"
    rows = [head, "|---" * (head.count("|") - 1) + "|"]

    def add(name, was, now, detail):
        rows.append("| " + " | ".join([safe(name), *([was] if old else []), now, safe(detail)]) + " |")

    for check in new["checks"]:
        was = before.get(check["id"], check)
        if check["status"] == "INFO":  # a plain fact, so show it instead of a grade
            add(check["name"], was["detail"], check["detail"], "")
        else:
            add(check["name"], was["status"], check["status"], check["detail"])
    black = ", ".join(f"{a:.2f}s to {b:.2f}s" for a, b in new["black"][:10])
    add("Black scenes", "FAIL" if old and old["black"] else "PASS", "FAIL" if black else "PASS", black or "none")
    return ["**All checks**", "", *rows, ""]


def comment_text(result, old, new, pictures, picture_url="", linked=True):
    """The pull request comment. `linked` is False when the pictures can't be shown inside it."""
    problems = result["groups"]["new"]
    title = safe(headline(result))
    lines = [MARKER, f"### {title}" if problems or result["exit_code"] else title, ""]
    links = [f"![{label}]({picture_url + name + '?raw=true' if picture_url else name})\n" for name, label in pictures]
    if pictures and not linked:
        links = ["Before/after pictures are in this workflow run's downloadable files."]
    if not problems:  # one line, and pictures if the video looks different
        if pictures and result.get("marked"):
            lines += [BOX_NOTE, ""]
        return "\n".join(lines + links).rstrip() + "\n"
    if result["note"]:
        lines += [safe(result["note"]), ""]
    if told_twice(result):
        lines += [FIXES[p["id"]] for p in problems if p["id"] in FIXES]
    else:
        lines += [item(p) for p in problems]
    lines += ["", *links]
    details = plain_list("Already there before this change", result["groups"]["existing"])
    details += plain_list("Fixed by this change", result["groups"]["fixed"])
    if old:
        details += [f"Length: {clock(old['seconds'], True)} before, {clock(new['seconds'], True)} after. "
                    f"Files: {safe(old['path'].name)}, {safe(new['path'].name)}", ""]
    details += checks_table(old, new)
    lines += ["", "<details><summary>Everything else</summary>", "", *details, "</details>"]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).rstrip() + "\n"


# ---------------------------------------------------------------- a page that plays both videos

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Before and after</title><style>
:root { color-scheme: light dark }
body { font: 16px/1.5 system-ui, sans-serif; max-width: 1100px; margin: 0 auto; padding: 20px }
h1 { font-size: 1.3rem; margin: 0 0 8px }
.videos { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, WIDEpx), 1fr)); gap: 16px }
figure { margin: 0; text-align: center } figcaption { font-weight: 600 }
img { max-width: 100%; margin: 8px 8px 0 0; vertical-align: top }
video { max-width: 100%; max-height: 62vh; background: #888 }
.controls { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 16px 0 }
button { font: inherit; padding: 8px 14px; cursor: pointer } input[type=range] { flex: 1; min-width: 160px }
</style></head><body>
<h1>VERDICT</h1>
PROBLEMS
<div class="videos">VIDEOS</div>
<div class="controls"><button id="play">Play both</button>
<input id="bar" type="range" min="0" max="SECONDS" step="0.01" value="0" aria-label="Time"><span id="time">0.0s</span>
<label><input id="sound" type="checkbox"> Sound from the new video</label></div>
<div class="controls">JUMPS</div>
PICTURES
<script>
const all = [...document.querySelectorAll("video")], last = all[all.length - 1], id = name => document.getElementById(name)
const show = at => { id("bar").value = at; id("time").textContent = (+at).toFixed(1) + "s" }
const go = at => { all.forEach(v => { v.pause(); v.currentTime = Math.min(at, v.duration || at) }); show(at) }
const lead = () => all.reduce((a, b) => (b.duration > a.duration ? b : a))
id("play").onclick = () => {
  if (!lead().paused) return all.forEach(v => v.pause())
  const at = lead().ended ? 0 : +id("bar").value
  all.forEach(v => { v.currentTime = Math.min(at, v.duration || at); if (at < v.duration) v.play() })
}
all.forEach(v => { v.onplay = v.onpause = () => id("play").textContent = lead().paused ? "Play both" : "Pause"
  v.ontimeupdate = () => { if (v === lead() && !v.paused) show(v.currentTime) }
  v.onerror = () => v.replaceWith("This browser can't play this file.") })
id("bar").oninput = event => go(+event.target.value)
id("sound").onchange = event => last.muted = !event.target.checked
document.querySelectorAll("[data-at]").forEach(b => b.onclick = () => go(+b.dataset.at))
</script></body></html>
"""


def link_to(path, folder):
    """A link from a page in `folder` to this file. Relative, so the page never shows private folder names."""
    try:
        return quote(os.path.relpath(path, folder).replace(os.sep, "/"))
    except ValueError:  # Windows: the video is on another drive
        return path.as_uri()


def page_text(result, old, new, pictures, folder):
    """A page that plays both videos in step, with a button for each moment worth looking at."""
    videos = "".join(f'<figure><figcaption>{name}</figcaption><video muted playsinline preload="auto" src="'
                     f'{html.escape(link_to(video["path"], folder))}"></video></figure>'
                     for name, video in (("Before", old), ("After", new)) if video)
    problems = "".join(f"<p>{html.escape(line)}</p>" for line in plain_lines(result))
    jumps = "".join(f'<button data-at="{at:.2f}">{clock(at, True)} {html.escape(title.capitalize())}</button>'
                    for at, title in result["moments"])
    images = "".join(f'<img src="{name}" alt="{html.escape(label)}">' for name, label in pictures)
    note = f"<p>{BOX_NOTE}</p>" if result.get("marked") else ""
    parts = {"VERDICT": html.escape(printable(headline(result))), "PROBLEMS": problems, "VIDEOS": videos, "JUMPS": jumps,
             "PICTURES": note + images, "WIDE": "420" if new["ratio"] > 1 else "240",
             "SECONDS": f"{max(video['seconds'] for video in (old, new) if video):.2f}"}
    return re.sub("|".join(parts), lambda found: parts[found[0]], PAGE)


# ---------------------------------------------------------------- JSON and plain text

def summary(result, old, new, pictures, page, comment):
    """What programs and coding agents get. Only plain file names, so it is safe to share."""
    def video(data):
        return data and {"file": printable(data["path"].name), "seconds": data["seconds"], "width": data["width"],
                         "height": data["height"]}

    def problems(group):
        return [{"id": p["id"], "level": p["level"], "text": sentence(p), "fix": FIXES.get(p["id"]),
                 "times": p["stretches"] or []} for p in result["groups"][group]]

    return {"video_diff": __version__, "status": result["status"], "exit_code": result["exit_code"],
            "verdict": printable(result["verdict"]), "note": result["note"], "old": video(old), "new": video(new),
            "new_problems": problems("new"), "fixed_problems": problems("fixed"), "older_problems": problems("existing"),
            "moments": [{"at": round(at, 2), "title": title.capitalize()} for at, title in result.get("moments", [])],
            "pictures": [name for name, _ in pictures], "page": page, "comment": comment}


def plain_lines(result):
    """What to do about the new problems, without any markup."""
    if told_twice(result):
        return [f"Try: {FIXES[p['id']]}" for p in result["groups"]["new"] if p["id"] in FIXES]
    lines = []
    for problem in result["groups"]["new"]:
        text, fix = sentence(problem), FIXES.get(problem["id"])
        lines.append(f"{ICON[problem['level']]} {text[0].upper()}{text[1:]}." + (f" Try: {fix}" if fix else ""))
    return lines


def terminal_text(result, old, new, pictures, folder, page, comment):
    lines = [printable(headline(result)), *(f"   {line}" for line in plain_lines(result))]
    if result["note"]:
        lines.append(f"   {result['note']}")
    if result["moments"]:
        lines.append("   Look at: " + ", ".join(f"{clock(at, True)} ({title.lower()})" for at, title in result["moments"]))
    lines.append("")
    for name, video in (("Before", old), ("After", new)):
        if video:
            lines.append(f"{name + ':':<14}{printable(video['path'].name)}  ({video['width']}x{video['height']}, "
                         f"{clock(video['seconds'], True)})")
    if pictures:
        more = f" to {pictures[-1][0]}" if len(pictures) > 1 else ""
        lines.append(f"{'Pictures:':<14}{folder / pictures[0][0]}{more}")
    if comment:
        lines.append(f"{'Comment:':<14}{folder / comment}")
    lines.append(f"{'Side by side:':<14}{folder / page}" if page else
                 "\nAdd --page to watch both videos side by side in your browser.")
    return "\n".join(lines)

"""Write the results: Markdown for a pull request, JSON for programs, text for a terminal. The page is in page.py."""
import re

from . import __version__
from .page import BOX_NOTE, page_text  # noqa: F401  (cli.py uses page_text from here)
from .words import FIXES, clock, printable, sentence

MARKER = "<!-- video-diff -->"  # .github/workflows/check.yml finds its own comment by this
ICON = {"FAIL": "\u274c", "WARN": "\u26a0\ufe0f"}
VERDICT_ICON = {"ok": "\u2705", "changed": "\U0001f440", "warn": ICON["WARN"], "fail": ICON["FAIL"],
                "first_run": "\u2139\ufe0f", "error": ICON["FAIL"]}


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

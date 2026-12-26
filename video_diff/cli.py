"""The video-diff command."""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from . import __version__, pictures, report
from .compare import could_not_check, judge, looks_different
from .measure import measure
from .tools import CannotCheck, find_tools
from .words import clock, printable

OUT = "video-diff-out"
RESULT, COMMENT, PAGE = "video-diff.json", "comment.md", "before-after.html"
EPILOG = """\
exit codes:
  0  no new failure (new warnings are shown, but do not fail)
  1  something new is broken
  2  could not check

Keep a copy of the old video before you render again, or there is nothing to compare with.
"""


def build_parser():
    parser = argparse.ArgumentParser(
        prog="video-diff", usage="%(prog)s OLD NEW [options]", allow_abbrev=False, epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Compare two renders of the same video and see what broke. Nothing leaves your computer.")
    parser.add_argument("videos", nargs="*", metavar="OLD NEW", help="the video from before your change, and the one from after it")
    parser.add_argument("--old", metavar="FILE", help="the same as OLD")
    parser.add_argument("--new", metavar="FILE", help="the same as NEW. Without an old video, it is only checked on its own")
    parser.add_argument("--out", default=OUT, metavar="DIR", help="where to save the results (default: %(default)s)")
    parser.add_argument("--page", action="store_true", help=f"save {PAGE}, which plays both videos side by side")
    parser.add_argument("--json", action="store_true", help="print the result as JSON, for scripts and coding agents")
    parser.add_argument("--comment", action="store_true", help=f"save {COMMENT}, a summary for a pull request")
    parser.add_argument("--no-pictures", action="store_true", help="do not make before/after pictures")
    parser.add_argument("--version", action="version", version=f"video-diff {__version__}")
    ci = parser.add_argument_group("for pull request checks")
    ci.add_argument("--old-optional", action="store_true",
                    help="if the old video is missing or unreadable, check the new one on its own instead of stopping")
    ci.add_argument("--picture-url", default="", metavar="PREFIX",
                    help=f"web address to put before the picture names in {COMMENT}")
    ci.add_argument("--unlinked-pictures", action="store_true", help=f"make pictures, but do not show them in {COMMENT}")
    return parser


def read_arguments(words):
    parser = build_parser()
    # A file called "-clip.mp4" must not be mistaken for an option.
    options = {name for action in parser._actions for name in action.option_strings}
    words = [f"./{word}" if word.startswith("-") and word not in options and os.path.exists(word) else word for word in words]
    args = parser.parse_intermixed_args(words)
    if args.videos:
        if args.old or args.new:
            parser.error("give the videos as OLD NEW or with --old and --new, not both")
        if len(args.videos) != 2:
            parser.error(f"give two videos, OLD and NEW ({len(args.videos)} given)")
        args.old, args.new = args.videos
    if not args.new:
        parser.error("give two videos: video-diff OLD NEW")
    return args


def prepare(folder):
    """Make the results folder and clear old results, so they are never mistaken for new ones."""
    if not folder.is_dir():
        folder.mkdir(parents=True)
        (folder / ".gitignore").write_text("*\n", encoding="utf-8")  # results don't belong in anyone's repository
    for name in (RESULT, PAGE, *(f"before-after-{n}.jpg" for n in range(1, pictures.MAX_PICTURES + 1))):
        (folder / name).unlink(missing_ok=True)
    comment = folder / COMMENT
    if comment.is_file() and comment.read_text(encoding="utf-8", errors="replace").startswith(report.MARKER):
        comment.unlink()


def measure_old(args):
    """Return (the old video or None, why there is none)."""
    if not args.old:
        return None, "There is no earlier video."
    path = Path(args.old).resolve()
    if args.old_optional and not path.is_file():
        return None, "The old code did not produce a video, so there is nothing to compare with."
    try:
        return measure(path), ""
    except CannotCheck as problem:
        if args.old_optional:
            return None, "The old video could not be read, so there is nothing to compare with."
        raise CannotCheck(f"Could not check the old video: {problem}")


def compare(args, out):
    """Return (result, old, new, pictures)."""
    try:
        find_tools()
    except CannotCheck as problem:
        raise CannotCheck(f"Could not check: {problem}")
    new_path = Path(args.new).resolve()
    if args.old and new_path.is_file() and Path(args.old).is_file() and new_path.samefile(args.old):
        raise CannotCheck("Could not check: OLD and NEW are the same file. Keep a copy of the old video before you render again.")
    try:
        new = measure(new_path)
    except CannotCheck as problem:
        raise CannotCheck(f"Could not check the new video: {problem}{'' if new_path.is_file() else ' Did the render fail?'}")
    old, note = measure_old(args)
    result = judge(old, new, note)

    problems = result["groups"]["new"]
    moments = pictures.choose_moments(problems, old, new)
    if old and not problems:
        changes = pictures.biggest_changes(old, new)
        moments = [(at, "BIGGEST CHANGE" if len(changes) == 1 else f"CHANGE {number} OF {len(changes)}", "INFO")
                   for number, at in enumerate(changes, 1)]
    result["moments"] = [(at, title) for at, title, _ in moments]
    saved = []
    if not args.no_pictures:
        with tempfile.TemporaryDirectory() as work:
            for at, title, level in moments:
                name = f"before-after-{len(saved) + 1}.jpg"
                marked = pictures.picture(out / name, old, new, at, title, level, Path(work))
                if marked is not None:
                    result["marked"] = result.get("marked", False) or marked
                    saved.append((name, f"{'Before and after' if old else 'New video'} at {clock(at, True)}: {title.lower()}"))
    if moments and not problems:
        result = looks_different(result, old, new, [at for at, _ in result["moments"]], len(saved))
    return result, old, new, saved


def run(args):
    folder = Path(args.out)
    out = folder.resolve()  # the terminal shows this one, so it can be opened from anywhere
    prepare(out)
    try:
        result, old, new, saved = compare(args, out)
    except Exception as problem:  # always leave a result behind, never only a traceback
        if not isinstance(problem, CannotCheck):
            print(f"ERROR: {type(problem).__name__}: {problem}", file=sys.stderr)
        reason = str(problem) if isinstance(problem, CannotCheck) else "Could not check: video-diff itself hit an error."
        result, old, new, saved = {**could_not_check(reason), "moments": []}, None, None, []

    page = PAGE if args.page and new else None
    if page:
        (out / PAGE).write_text(report.page_text(result, old, new, saved, out), encoding="utf-8", errors="replace")
    if args.comment:
        (out / COMMENT).write_text(report.comment_text(result, old, new, saved, args.picture_url, not args.unlinked_pictures),
                                   encoding="utf-8", errors="replace")
    summary = report.summary(result, old, new, saved, page, COMMENT if args.comment else None)
    (out / RESULT).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps({**summary, "out": args.out}, indent=2))
    elif result["status"] == "error":
        print(printable(report.headline(result)), file=sys.stderr)
    else:
        print(report.terminal_text(result, old, new, saved, out, page, summary["comment"]))
    return result["exit_code"]


def main(words=None):
    for stream in (sys.stdout, sys.stderr):  # never crash on a character this terminal can't show
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    args = read_arguments(sys.argv[1:] if words is None else words)
    try:
        return run(args)
    except OSError as problem:  # exit code 1 would claim that the video broke
        reason = f"Could not check: the results folder cannot be used ({problem.strerror})."
        if args.json:
            print(json.dumps({"video_diff": __version__, "status": "error", "exit_code": 2, "verdict": reason}, indent=2))
        print(report.headline(could_not_check(reason)), file=sys.stderr)
        return 2

"""The video-diff command."""
import argparse
import filecmp
import json
import os
import sys
import tempfile
from pathlib import Path

from . import __version__, pictures, report
from .compare import could_not_check, could_not_line_up, judge, looks_different, other_length, scenes_compared
from .measure import NoFile, look_at, measure
from .scene_align import MAX_SECONDS, CannotAlign, align_videos
from .tools import CannotCheck, find_tools, helpers, say
from .words import printable

OUT = "video-diff-out"
RESULT, COMMENT, PAGE = "video-diff.json", "comment.md", "before-after.html"
EPILOG = """\
exit codes:
  0  no new failure (new warnings are shown, but do not fail)
  1  something new is broken
  2  could not check
  130  stopped with Ctrl-C

Keep a copy of the old video before you render again, or there is nothing to compare with.
"""


class Parser(argparse.ArgumentParser):
    def _print_message(self, message, file=None):  # so `video-diff --help | head` ends quietly too
        if message:
            say(message, file or sys.stderr, end="")


def build_parser():
    parser = Parser(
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
    with tempfile.TemporaryFile(dir=folder):  # fails now, not after all the work, if nothing can be saved here
        pass
    for name in (RESULT, PAGE, *(f"before-after-{n}.jpg" for n in range(1, pictures.MAX_PICTURES + 1))):
        (folder / name).unlink(missing_ok=True)
    comment = folder / COMMENT
    if comment.is_file() and comment.read_text(encoding="utf-8", errors="replace").startswith(report.MARKER):
        comment.unlink()


def for_new(step, path):
    """Do this with the new video, and say which video it was if that does not work."""
    try:
        return step(path)
    except CannotCheck as problem:
        raise CannotCheck(f"Could not check the new video: {problem}"
                          f"{' Did the render fail?' if isinstance(problem, NoFile) else ''}")


def for_old(step, path, optional):
    """The same for the old video. If it is optional, return the reason instead of stopping."""
    try:
        return step(path), ""
    except CannotCheck as problem:
        if not optional:
            raise CannotCheck(f"Could not check the old video: {problem}")
        return None, ("The old code did not produce a video, so there is nothing to compare with."
                      if isinstance(problem, NoFile) else
                      "The old video could not be read, so there is nothing to compare with.")


def together(*jobs):
    """Do these (function, words...) at the same time, and return their results in this order."""
    with helpers(len(jobs)) as pool:
        waiting = [pool.submit(*job) for job in jobs]
        return [job.result() for job in waiting]


def measure_both(args):
    """Return (old video or None, new video, why there is no old one, whether both files are exactly the same)."""
    path = Path(args.new).resolve()
    if not args.old:
        return None, *together((for_new, measure, path)), "There is no earlier video.", False
    old_path = Path(args.old).resolve()
    # Look at both files first, because measuring takes much longer. If neither is any good, it names the new one.
    _, (_, note) = together((for_new, look_at, path), (for_old, look_at, old_path, args.old_optional))
    if note:
        return None, *together((for_new, measure, path)), note, False
    if path.samefile(old_path):
        raise CannotCheck("Could not check: OLD and NEW are the same file. Keep a copy of the old video before you render again.")
    if filecmp.cmp(old_path, path, shallow=False):  # then every measurement would be the same too
        new, = together((for_new, measure, path))
        return {**new, "path": old_path}, new, "", True
    new, (old, note) = together((for_new, measure, path), (for_old, measure, old_path, args.old_optional))
    return old, new, note, False


def line_up(old, new):
    """Find what changed between two videos of different lengths. Return (an Alignment or None, why there is none)."""
    if max(old["seconds"], new["seconds"]) > 60:
        say("The length changed, so the scenes are being lined up. This can take a minute.", sys.stderr)
    try:
        found = align_videos(old["path"], new["path"])
    except CannotAlign as problem:
        return None, str(problem)
    return (None, found.note) if found.note else (found, "")


def compare(args, out):
    """Return (result, old, new, pictures)."""
    try:
        find_tools()
    except CannotCheck as problem:
        raise CannotCheck(f"Could not check: {problem}")
    old, new, note, same_file = measure_both(args)
    result = judge(old, new, note)

    moments = pictures.choose_moments(result["groups"]["new"], old, new)
    changes, frames, found, why = [], {}, None, ""
    if old and other_length(old, new):
        # The same moment is at another time now. A broken picture is worse news than an edit, so that is shown alone.
        if not any(moment.level == "FAIL" for moment in moments):
            found, why = line_up(old, new)
        scenes = pictures.scene_moments(found) if found else []
        moments = moments[:pictures.MAX_PICTURES - len(scenes)] + scenes
    elif old and not moments and not same_file:  # a problem you can only hear must not hide a changed picture
        changes = pictures.biggest_changes(old, new, frames)
        moments = [pictures.Moment(at, "BIGGEST CHANGE" if len(changes) == 1 else f"CHANGE {number} OF {len(changes)}")
                   for number, at in enumerate(changes, 1)]
    result["moments"] = moments
    saved = []
    if not args.no_pictures:
        places = [moment.places for moment in moments if moment.places not in frames]
        frames.update(pictures.grab_both(old, new, places, pictures.panel_size(new)))
        with tempfile.TemporaryDirectory() as work:
            for moment in moments:
                name = f"before-after-{len(saved) + 1}.jpg"
                marked = pictures.picture(out / name, old, new, moment, frames[moment.places], Path(work))
                if marked is not None:
                    result["marked"] = result.get("marked", False) or marked
                    saved.append((name, moment.caption(bool(old))))
    if changes:
        result = looks_different(result, old, new, changes, len(saved))
    elif found:
        result = scenes_compared(result, old, new, found, len(saved), MAX_SECONDS)
    elif why:
        result = could_not_line_up(result, why)
    return result, old, new, saved


def run(args):
    folder = Path(args.out)
    out = folder.resolve()  # the terminal shows this one, so it can be opened from anywhere
    prepare(out)
    try:
        result, old, new, saved = compare(args, out)
    except Exception as problem:  # always leave a result behind, never only a traceback
        if not isinstance(problem, CannotCheck):
            say(f"ERROR: {type(problem).__name__}: {problem}", sys.stderr)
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
        say(json.dumps({**summary, "out": args.out}, indent=2))
    elif result["status"] == "error":
        say(printable(report.headline(result)), sys.stderr)
    else:
        say(report.terminal_text(result, old, new, saved, out, page, summary["comment"]))
    return result["exit_code"]


def main(words=None):
    for stream in (sys.stdout, sys.stderr):  # never crash on a character this terminal can't show
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        return start(read_arguments(sys.argv[1:] if words is None else words))
    except KeyboardInterrupt:  # helpers() has already stopped every ffmpeg
        say("Stopped before it was finished, so there is no result.", sys.stderr)
        return 130  # what programs return after Ctrl-C


def start(args):
    try:
        return run(args)
    except OSError as problem:  # exit code 1 would claim that the video broke
        reason = f"Could not check: the results folder cannot be used ({problem.strerror})."
        if args.json:
            say(json.dumps({"video_diff": __version__, "status": "error", "exit_code": 2, "verdict": reason}, indent=2))
        say(report.headline(could_not_check(reason)), sys.stderr)
        return 2

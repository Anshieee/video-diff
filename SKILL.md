---
name: video-diff
description: "Compares two renders of the same video and reports what broke: black scenes, lost sound, black bars, frozen picture, cut-off files, changed size. Use after editing code that makes a video (Remotion, HyperFrames, OpenMontage, Manim, MoviePy, ffmpeg scripts), before saying the change is done, or when the user asks 'did I break the video?', 'compare these two videos' or 'what changed in this render?'. Needs a video from before the change and one from after it. Not for judging a single video or for editing videos."
license: MIT
compatibility: Requires Python 3.9+ and ffmpeg (including ffprobe) on the PATH. No network access or API keys needed.
---

# video-diff

Run this after changing code that makes a video. A render that finishes without an error can still be black, silent or cut off.

## Steps

1. **Before you edit, keep the old video.** Copy the current render somewhere safe, such as `old.mp4` in a temporary folder. If there is none, render the unchanged code first. If you already edited the code, render the last commit in a separate checkout. Don't undo the user's changes to get it.
2. Make the change and render again, with the same settings.
3. Compare:

   ```bash
   video-diff old.mp4 new.mp4 --json --page
   ```

   If the command is not installed, run it from this skill's folder with full paths to the videos, and `--out` set to a folder in the user's project:

   ```bash
   python3 -m video_diff /full/path/old.mp4 /full/path/new.mp4 --json --page --out /full/path/video-diff-out
   ```

4. Act on `status`:

   | `status` | Exit code | What to do |
   |---|---|---|
   | `ok` | 0 | Say that no problem and no visible change was found. If the change was meant to be visible, find out why it isn't |
   | `changed` | 0 | Open every file in `pictures` and look. Is each difference what the user asked for? If the length changed there are no pictures, so check that the new length is intended |
   | `warn` | 0 | Look at `new_problems`. Fix it, or tell the user why it is on purpose |
   | `fail` | 1 | Something in `new_problems` broke. Use its `times` and `fix`, repair the code, render and compare again |
   | `first_run` | 0 | There was no old video, so nothing was compared. Say so |
   | `error` | 2 | Nothing was checked. Read `verdict`. Never report this as a pass |

5. Tell the user the `verdict`, and the path to `before-after.html` inside `out`, which plays both videos side by side.

## Reading the JSON

- `new_problems`, `fixed_problems` and `older_problems` hold `id`, `level` (`FAIL` or `WARN`), `text`, `fix` and `times` (a list of `[start, end]` in seconds).
- `older_problems` were there before the change. Mention them, but don't fix them unless asked.
- `moments` are the times worth looking at. `pictures` and `page` are file names inside `out`.

## Rules

- **Compare with the video from before the whole task**, not with the last broken attempt.
- **Don't make a failure go away** by comparing with another file or trimming the video. If the user wanted the change, such as a new size, say that the failure is expected.
- **A pass is not proof that the video is good.** This can't notice a wrong caption, the wrong clip, text that runs off the screen, or the wrong music. Look at the pictures.
- The videos never leave the computer. Don't upload them anywhere unless the user asks.

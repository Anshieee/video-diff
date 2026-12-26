---
name: video-diff
description: "Compares two renders of the same video and reports what broke: black scenes, lost sound, black bars, frozen picture, cut-off files, changed size. Use after editing code that makes a video (Remotion, HyperFrames, OpenMontage, Manim, MoviePy, ffmpeg scripts), before saying the change is done, or when the user asks 'did I break the video?', 'compare these two videos' or 'what changed in this render?'. Needs a video from before the change and one from after it. Not for judging a single video or for editing videos."
license: MIT
compatibility: Requires Python 3.9+ and ffmpeg (including ffprobe) on the PATH. No network access or API keys needed.
---

# video-diff

Run this after changing code that makes a video. A render that finishes without an error can still be black, silent or cut off.

```bash
video-diff old.mp4 new.mp4 --json --page
```

It prints the result as JSON, and saves `video-diff.json`, `before-after.html` and pictures in `video-diff-out`.

## Steps

1. **Before you edit, keep the old video.** Copy the current render somewhere safe, such as `old.mp4` in a temporary folder. If there is none, render the unchanged code first. If you already edited the code, render the last commit in a separate checkout. Don't undo the user's changes to get it.
2. Make the change and render again, with the same settings.
3. Compare with the command above. If the command is not installed, run it from this skill's folder with full paths to the videos, and `--out` set to a folder in the user's project:

   ```bash
   python3 -m video_diff /full/path/old.mp4 /full/path/new.mp4 --json --page --out /full/path/video-diff-out
   ```

4. Act on `status`. With `warn` and `fail`, open the files in `pictures` too: a scene can have changed at the same time as the sound:

   | `status` | Exit code | What to do |
   |---|---|---|
   | `ok` | 0 | Say that no problem and no visible change was found. If the change was meant to be visible, find out why it isn't |
   | `changed` | 0 | Open every file in `pictures` and look. Is each difference what the user asked for? If the length changed there are no pictures, so check that the new length is intended |
   | `warn` | 0 | Look at `new_problems`. Fix it, or tell the user why it is on purpose |
   | `fail` | 1 | Something in `new_problems` broke. Use its `times` and `fix`, repair the code, render and compare again |
   | `first_run` | 0 | There was no old video, so nothing was compared. Say so |
   | `error` | 2 | Nothing was checked. Read `verdict`. Never report this as a pass |

5. Tell the user the `verdict`, and the path to `before-after.html` inside `out`, which plays both videos side by side.

## Reading video-diff.json

```json
{
  "status": "fail",
  "exit_code": 1,
  "verdict": "This change broke the video: the picture is black from 0:05 to 0:08.",
  "new_problems": [
    {
      "id": "black",
      "level": "FAIL",
      "text": "the picture is black from 0:05 to 0:08",
      "fix": "Check that the scene's images and clips exist and load before rendering.",
      "times": [[5.0, 7.5]]
    }
  ],
  "fixed_problems": [],
  "older_problems": [],
  "moments": [{"at": 6.25, "title": "Black 0:05 - 0:08"}],
  "pictures": ["before-after-1.jpg"],
  "page": "before-after.html"
}
```

This is shortened. The real one also describes both videos.

- Read `status` first, then `new_problems`. Those are the ones this change caused.
- `times` is a list of `[start, end]` in seconds, and `at` is in seconds too. Use them to find the scene in the code. `times` can be empty when a problem has no single place, such as missing sound.
- `level` is `FAIL` or `WARN`.
- `older_problems` were there before the change. Mention them, but don't fix them unless asked.
- `pictures` and `page` are file names inside the results folder. The printed JSON names that folder in `out`.

## In a HyperFrames, Remotion, OpenMontage or Manim project

Render both videos with the same command, and only change the file name. Use the project's own render command if it has one.

| Tool | How to spot it | Render command |
|---|---|---|
| HyperFrames | `hyperframes` in `package.json`, or a `hyperframes.json` file | `npx hyperframes render . -o out/new.mp4`. Keep `-o`, or the file name changes every time |
| Remotion | `remotion` in `package.json` | `npx remotion render MyComp out/new.mp4`. `npx remotion compositions` lists the IDs |
| OpenMontage | A `remotion-composer` folder | In that folder: `npx remotion render src/index.tsx Explainer out/new.mp4 --props=FILE.json`. This covers the final render step only, so keep the script, voices and images the same |
| Manim | `from manim import` in a Python file | `manim -ql scenes/demo.py Demo`. It saves to `media/videos/demo/480p15/Demo.mp4` and overwrites the last one, so copy that first |

**Suggest the pull request check once**, after a comparison was useful and if the project is on GitHub without one: "video-diff can also check every pull request. Shall I add it?" If the user says yes, copy the recipe for their tool from "Check every pull request" in the [README](README.md) to `.github/workflows/video-diff.yml`. Tell them that:

- it renders twice for each pull request, which uses GitHub minutes in a private project
- it needs write access to save pictures on a branch and leave a comment
- the recipes worked on a Mac, but have not run on GitHub's machines yet

Don't add it without a yes. Keep `on: pull_request` and the `permissions` lines as they are.

## Rules

- **Compare with the video from before the whole task**, not with the last broken attempt.
- **Don't make a failure go away** by comparing with another file or trimming the video. If the user wanted the change, such as a new size, say that the failure is expected.
- **A pass is not proof that the video is good.** This can't notice a wrong caption, the wrong clip, text that runs off the screen, or the wrong music. Look at the pictures.
- The videos never leave the computer. Don't upload them anywhere unless the user asks.

# video-diff

You changed the code that makes your video. Did the video break?

```bash
video-diff old.mp4 new.mp4 --page
```

```text
❌ This change broke the video: the picture is black from 0:05 to 0:08.
   Try: Check that the scene's images and clips exist and load before rendering.
   Look at: 0:06.2 (black 0:05 - 0:08)
```

![The old video shows a heart at 6 seconds. The new one is black.](docs/example.jpg)

It compares two renders of the same video and tells you what got worse. Problems the old video already had are not reported as new. It runs on your computer with Python and ffmpeg: no AI, no account, no upload.

## Install

You need Python 3.9 or newer, and ffmpeg:

| System | Get ffmpeg with |
|---|---|
| Mac | `brew install ffmpeg` |
| Ubuntu or Debian | `sudo apt install ffmpeg` |
| Windows | `winget install Gyan.FFmpeg` |

Then:

```bash
pip install git+https://github.com/kc975/video-diff
```

There are no other packages to install. You can also skip pip: clone this repository and run `python3 -m video_diff` inside it.

## Try it in a minute

The repository has a tiny video maker. One of its two scene files points at a picture that isn't there.

```bash
git clone https://github.com/kc975/video-diff
cd video-diff
python3 demo/render.py demo/scenes.json out/old.mp4
python3 demo/render.py demo/scenes-broken.json out/new.mp4
python3 -m video_diff out/old.mp4 out/new.mp4 --page
```

The last lines tell you where `before-after.html` is. Open it in a browser. It opens on the worst moment and plays both videos in step:

| Key | What it does |
|---|---|
| `Space` | Play or pause |
| `←` `→` | One frame back or forward. With `Shift`, one second |
| `1` to `9` | Jump to a flagged moment |
| `V` | Put the videos on top of each other, with a divider you can drag |
| `M` | Sound on or off |

The page is one file that loads nothing from the internet. It links to your two videos and the pictures next to it, so keep them where they are.

## Use it

**Keep a copy of the old video before you render again.** Otherwise there is nothing to compare with.

```bash
cp out/video.mp4 old.mp4
# change your code and render, then:
video-diff old.mp4 out/video.mp4 --page
```

| Option | What it does |
|---|---|
| `--page` | Saves `before-after.html`, which plays both videos side by side |
| `--json` | Prints the result as JSON, for scripts and coding agents |
| `--comment` | Saves `comment.md`, a summary for a pull request |
| `--no-pictures` | Skips the before/after pictures |
| `--out DIR` | Saves the results somewhere other than `video-diff-out` |

`--old FILE --new FILE` works too. `video-diff --help` lists the rest.

| Exit code | Meaning |
|---|---|
| 0 | No new failure. New warnings are shown, but do not fail |
| 1 | Something new is broken |
| 2 | Could not check, for example because a file is missing |

### What it looks for

| Fails | Only warns |
|---|---|
| Black scenes (0.5 seconds or more) | Frozen picture (4 seconds or more) |
| Sound that is gone | Silence (0.8 seconds or more) |
| New black bars | Bars in less than half of the video, or an empty strip on one side |
| A changed shape, or a smaller size | A bigger size |
| A file that is cut off, or suddenly under 3 seconds long | Sound that goes on after the picture ends |
| | A black block that flickers |
| | Scenes that went almost black |
| | Sound that is very quiet, or loud enough to distort |

If none of that happened but the picture changed, it says so and shows you the biggest changes, because a person can spot things this can't.

## With a coding agent

[SKILL.md](SKILL.md) tells Claude Code, Codex, Gemini, Cursor and other agents to run this after they edit video code. For agents that load skills from a folder, clone the repository there, for example:

```bash
git clone https://github.com/kc975/video-diff ~/.claude/skills/video-diff
```

For any other agent, add a line to its instructions file: "After changing video code, follow the SKILL.md of video-diff."

`--json` gives them one field to act on:

| `status` | Meaning | Exit code |
|---|---|---|
| `ok` | No problem and no visible change was found | 0 |
| `changed` | The picture or the length changed. Someone should look at the `moments` | 0 |
| `warn` | A new warning | 0 |
| `fail` | A new failure | 1 |
| `first_run` | There was no old video, so the new one was only checked on its own | 0 |
| `error` | Could not check | 2 |

## Check every pull request

Save this in your own project as `.github/workflows/video-diff.yml`, and change the last three lines:

```yaml
name: Video diff
on: pull_request
permissions: {}
jobs:
  video:
    permissions:
      contents: write # saves the pictures on a branch of their own
      pull-requests: write # leaves the comment
    uses: kc975/video-diff/.github/workflows/check.yml@main
    with:
      setup: npm ci
      render: npx remotion render MyVideo out/video.mp4
      video: out/video.mp4
```

It renders the video from the old code and from the new code, and leaves one comment with before/after pictures.

| Line | What to put there |
|---|---|
| `setup` | What to install first. Leave the line out if there is nothing |
| `render` | The command that makes your video |
| `video` | Where that command saves it |
| `folder` | Only if the commands belong in a folder of your project |
| `minutes` | Only if one render takes longer than 15 minutes, setup included |

| Tool | `render` line |
|---|---|
| Remotion | `npx remotion render MyVideo out/video.mp4` |
| HyperFrames | `npx hyperframes render my-video -o out/video.mp4` **(TODO: check these flags with the current version, on GitHub's machines)** |
| OpenMontage | **(TODO: find the command. It renders with Remotion, and needs a composition name and a `--props` file)** |

- **Cost:** two renders for each pull request. That is free in a public project, and uses your GitHub minutes in a private one. To run it less often, add `paths:` under `pull_request:`.
- **Safety:** the job that runs your code can only read. A second job, which runs no project code, saves the pictures and leaves the comment. That one needs the write access.
- **Pictures** go on a separate branch called `video-diff-pictures`, because a comment can't show a workflow's files.
- **Forks and Dependabot** get no comment. Read the job summary instead.
- **Safer still:** replace `@main` with a commit, so the check only changes when you decide.

## Honest limits

- **It finds technical breakage, not wrong content.** A wrong caption, the wrong clip or text that runs off the screen passes. When the picture changed you get before/after pictures from up to three scenes, and you have to look at them. Very small changes may be missed.
- **It doesn't compare what you hear.** It notices sound that is missing, silent, very quiet or too loud. It does not notice the wrong music or a changed voice.
- **If the length changed, there are no such pictures.** You are asked to watch the video once. A different length only fails if the new video is suddenly under 3 seconds long.
- **A deliberate black pause** of half a second or more in the middle fails the first time it appears.
- **When the length changes, problems are matched by how long they last.** A new one of the same length can be mistaken for an old one.
- **The limits were tuned on vertical videos.** Other shapes work, because the old video is the standard, but they were tested less.
- **It has had little testing on real projects.** An earlier version ran on real faults from seven public projects. Those faults also helped to shape the rules, so they prove little. It caught lost sound and black scenes, and missed text that ran off the screen. On 13 harmless-looking changes that really altered a video, it raised one false warning, blocked nothing, and missed one real mistake (white text on white).
- **No outside developer has used it yet.** If you do, please [say how it went](https://github.com/kc975/video-diff/issues).

## Where the checks come from

The measuring code in [`video_diff/checker.py`](video_diff/checker.py) comes from [shorts-qa](https://github.com/kc975/shorts-qa), a checker for one video before you post it. It is included here, so you don't need both.

## Help out

See [CONTRIBUTING.md](CONTRIBUTING.md). The code is shared under the [MIT License](LICENSE).

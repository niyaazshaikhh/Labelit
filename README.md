<h1 align="center"><img src="docs/visuals/poster.png" width="100%" alt="Labelit — Label files, mark up images and export a brief." /></h1>

<p align="center">
  <strong><a href="https://github.com/niyaazshaikhh/Labelit/releases/download/labelit-v0.2.1/Labelit-v0.2.1-windows-x64.zip">Download for Windows x64 ↓</a></strong>
  &nbsp; · &nbsp; <a href="#how-it-works">How it works</a>
  &nbsp; · &nbsp; <a href="#first-review">Try a sample</a>
  &nbsp; · &nbsp; <a href="docs/USER_GUIDE.md">User guide</a>
</p>

<p align="center">Extract the ZIP and open <strong>Labelit.exe</strong>. Works offline on Windows 10 and 11.</p>

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/screenshots/01-home-dark.png" />
  <img src="docs/visuals/tour.gif" width="100%" alt="Labelit’s dark and light workspaces, visual workflow canvas, non-destructive image editor and Command Palette." />
</picture>

## How it works

[![Collect files read-only, organize them with domain packs and @links, mark images or specific pages, lines and timestamps, map the review workflow, then export a structured bundle.](docs/visuals/how-it-works.png)](docs/visuals/how-it-works.svg)

In this review, the notebook cover needs to match `@hero-banner.png`. The reviewer can follow the link to see the exact reference. **Your originals stay untouched.**

## First review

1. Press <kbd>Ctrl</kbd> + <kbd>L</kbd> to focus the **folder path bar**. Type or paste a folder path and press <kbd>Enter</kbd>. Drag two images into the **Workspaces** tray.
2. Double-click an image to mark it up. Type `@` in the workspace note to link the other file.
3. Choose **References** for a brief that points to your files, or **Resources** to include copies.

<details>
<summary><strong>Try it with the poster artwork</strong> · Can you spot the problem in the square crop?</summary>

<p>
  <a href="docs/visuals/landscape.png"><img src="docs/visuals/landscape.png" width="62%" alt="Original landscape with the full sun above a mountain ridge" /></a>
  <a href="docs/visuals/square.png"><img src="docs/visuals/square.png" width="35.3%" alt="Square version with the right edge of the sun cut off" /></a>
</p>

Open [landscape.png](docs/visuals/landscape.png) and [square.png](docs/visuals/square.png). Use **Download raw file** on each and save them together. Add both to your workspace.

<details>
<summary>Reveal a sample review note</summary>

Draw an arrow at the right edge of the square. In the workspace note, type `@` and choose `landscape.png` to link the original.

> The crop cuts off the sun. Shift the crop to the right until the whole circle fits, as in @landscape.png.

Choose **Resources** so the reviewer can compare both files without access to your PC.

</details>
</details>

<details>
<summary><strong>Explore the screens</strong> · Workspace, editor, workflow and keyboard commands</summary>

The example uses the Packaging workspace. [Domain packs](docs/USER_GUIDE.md#4-domain-packs-customizing-for-any-field) also cover UI/UX, software QA, photo and video, research and documents, and general projects.

[Supported files](docs/USER_GUIDE.md#5-supported-file-types-adapters) include `.png`, `.svg`, `.cdr`, `.pdf`, `.py`, `.md`, `.csv` and `.mp4`. You can mark a PDF page, a range of code lines or a video timestamp.

Select any image for the full view.

| [Dark workspace](docs/screenshots/01-home-dark.png) | [Light workspace](docs/screenshots/02-home-light.png) |
| --- | --- |
| [![Dark workspace](docs/screenshots/01-home-dark.png)](docs/screenshots/01-home-dark.png) | [![Light workspace](docs/screenshots/02-home-light.png)](docs/screenshots/02-home-light.png) |
| [Image editor](docs/screenshots/04-image-editor.png) | [Workflow canvas](docs/screenshots/03-workflow-canvas.png) |
| [![Numbered review marks](docs/screenshots/04-image-editor.png)](docs/screenshots/04-image-editor.png) | [![Files connected to a review step](docs/screenshots/03-workflow-canvas.png)](docs/screenshots/03-workflow-canvas.png) |

Press <kbd>Ctrl</kbd> + <kbd>Shift</kbd> + <kbd>P</kbd> to search commands by name.

<img src="docs/screenshots/05-command-palette.png" width="430" alt="Labelit command palette" />

</details>

<details>
<summary><strong>For developers</strong> · Setup, architecture and contributing</summary>

[Architecture diagram](ARCHITECTURE.md) · [Export schema](docs/LABELS_SCHEMA.md) · [Contribute](CONTRIBUTING.md)

To run from source, install Python 3.11 or newer and Git. Open PowerShell and run the following commands.

```powershell
git clone https://github.com/niyaazshaikhh/Labelit.git
cd Labelit
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
.\run.bat
```

[Setup and builds](docs/SETUP.md) · [Latest release and checksums](https://github.com/niyaazshaikhh/Labelit/releases/latest)

</details>

[Workflow examples](docs/PRACTITIONER_GUIDE.md) · [What’s new](CHANGELOG.md) · [Security](SECURITY.md) · [License](LICENSE)

## Star history

<a href="https://github.com/niyaazshaikhh/Labelit/stargazers">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/visuals/stars.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/visuals/stars-light.svg" />
    <img alt="Labelit star history chart" src="docs/visuals/stars.svg" width="100%" />
  </picture>
</a>

<sub>Automatically updated on every star and daily at 00:00 UTC · <a href="https://github.com/niyaazshaikhh/Labelit/stargazers">Live stargazers</a> · <a href="docs/visuals/stars.csv">History CSV</a></sub>

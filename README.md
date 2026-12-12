# Automated Talking-Head Video Editor

Turn a raw talking-head video into a polished, vertical **9:16 (1080×1920)** short-form video automatically using **GitHub Actions**, **Python**, **faster-whisper**, **Pillow**, and **FFmpeg** — no traditional timeline editor required.

## Repository Structure

```text
.
├── .github/workflows/
│   └── edit-video.yml        # GitHub Actions manual workflow
├── scripts/
│   └── render_video.py       # Download, transcribe, style & render pipeline
├── styles/
│   └── styles.json           # Visual presets (clean_creator, bold_viral, soft_story)
└── README.md
```

> `work/` and `output/` are created automatically at runtime.

---

## 1. Prepare Your Google Drive Video

Before running the workflow, make sure GitHub Actions can download your video:

1. Upload your raw talking-head video (e.g., `.mp4` or `.mov`) to **Google Drive**.
2. Right-click the file (or tap **⋯** on mobile) and choose **Share**.
3. Under **General access**, change **Restricted** to **Anyone with the link**.
4. Ensure the role on the right is set to **Viewer**.
5. Tap **Copy link**. You can paste either the full URL or just the file ID (the string between `/d/` and `/view`).

---

## 2. Run the Workflow (Mobile or Desktop)

You don't need to install anything locally — run everything right from GitHub:

1. Open your repository on GitHub (browser or the GitHub mobile app).
2. Go to the **Actions** tab.
3. Select **Edit Talking-Head Video** in the left workflow list (or workflow menu on mobile).
4. Click/tap **Run workflow**.
5. Fill in the form:
   - **Google Drive video share URL or file ID**: Paste your Drive link.
   - **Visual style preset**: Choose `clean_creator`, `bold_viral`, or `soft_story`.
   - **Text shown inside the callout card**: Optional banner text (defaults to `Watch This Key Point`).
   - **Comma-separated keywords to highlight in captions**: e.g. `growth, system, secret`.
   - **Include Picture-in-Picture (PiP) mini-window**: Check or uncheck as desired.
6. Press the green **Run workflow** button and wait a few minutes for the run to complete.

---

## 3. Download the Finished Video

1. Inside the **Actions** tab, open your completed workflow run.
2. Scroll down to the **Artifacts** section at the bottom of the page.
3. Click/tap **`edited-talking-head-video`** to download the `.zip` archive.
4. Unzip it to get **`edited_video.mp4`**, ready to post on Reels, TikTok, or YouTube Shorts.

---

## 4. Style Presets (`styles/styles.json`)

| Preset | Vibe | Highlight Color | Subtitle Box | Zoom Intensity |
| --- | --- | --- | --- | --- |
| `clean_creator` | Crisp, modern creator look | Cyan (`#00E5FF`) | Translucent dark slate | `0.05` (subtle) |
| `bold_viral` | High-contrast short-form pop | Bright yellow (`#FFD600`) | Heavy outline, no box | `0.09` (punchy) |
| `soft_story` | Warm editorial storytelling | Amber (`#FFB74D`) | Soft translucent espresso | `0.03` (gentle) |

You can edit colors, font sizes, margins, zoom intensity, and callout styling directly in `styles/styles.json`.

---

## 5. Optional: Add a Visual Storyboard Preview Step

If you want to inspect the framing, callout placement, and caption styling *before* committing to a full FFmpeg encode, you can add a quick storyboard preview step to `.github/workflows/edit-video.yml` that extracts 4 evenly spaced preview frames into a single contact sheet:

```yaml
      - name: Generate storyboard preview
        run: |
          mkdir -p output
          ffmpeg -y -i output/edited_video.mp4 \
            -vf "fps=4/$(ffprobe -v error -show_entries format=duration -of csv=p=0 output/edited_video.mp4),scale=360:-1,tile=2x2" \
            -frames:v 1 output/storyboard_preview.jpg

      - name: Upload storyboard preview
        uses: actions/upload-artifact@v4
        with:
          name: storyboard-preview
          path: output/storyboard_preview.jpg
```

For a true **pre-render** preview, you can also run `python scripts/render_video.py` up to the subtitle/callout generation steps or pass a short `-t 5` trim flag in FFmpeg to render a 5-second test clip first.

---

## Local Testing (Optional)

If you have Python 3.11+ and FFmpeg installed locally:

```bash
pip install faster-whisper gdown pillow

DRIVE_LINK_OR_ID="your_google_drive_link_or_id" \
EDIT_STYLE="clean_creator" \
CALLOUT_TEXT="Watch This Key Point" \
HIGHLIGHT_KEYWORDS="important,tips,results" \
ENABLE_PIP="true" \
python scripts/render_video.py
```

The finished file will be saved to `output/edited_video.mp4`.

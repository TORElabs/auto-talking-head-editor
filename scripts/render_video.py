#!/usr/bin/env python3
"""Automated vertical (9:16) talking-head video editor.

Downloads a source video from Google Drive, transcribes speech with
faster-whisper, builds styled ASS captions with keyword highlighting,
generates a transparent PNG callout card with a pointer arrow via Pillow,
and renders the final 1080x1920 MP4 using FFmpeg.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

# Target output canvas (9:16 vertical short-form video)
CANVAS_WIDTH = 1080
CANVAS_HEIGHT = 1920

# Project directories (created automatically)
ROOT_DIR = Path(__file__).resolve().parent.parent
STYLES_PATH = ROOT_DIR / "styles" / "styles.json"
WORK_DIR = ROOT_DIR / "work"
OUTPUT_DIR = ROOT_DIR / "output"

SOURCE_VIDEO_PATH = WORK_DIR / "source_video.mp4"
SUBTITLES_PATH = WORK_DIR / "captions.ass"
CALLOUT_PNG_PATH = WORK_DIR / "callout_overlay.png"
OUTPUT_VIDEO_PATH = OUTPUT_DIR / "edited_video.mp4"


def env_bool(name: str, default: bool = False) -> bool:
    """Parse a boolean environment variable."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def load_style(style_name: str) -> dict[str, Any]:
    """Load a visual preset from styles/styles.json."""
    if not STYLES_PATH.exists():
        raise FileNotFoundError(f"Style config not found: {STYLES_PATH}")

    with STYLES_PATH.open("r", encoding="utf-8") as f:
        styles = json.load(f)

    if style_name not in styles:
        available = ", ".join(sorted(styles.keys()))
        raise ValueError(
            f"Unknown EDIT_STYLE '{style_name}'. Available presets: {available}"
        )

    return styles[style_name]


def extract_drive_file_id(link_or_id: str) -> str:
    """Extract a Google Drive file ID from a URL or return the raw ID."""
    value = link_or_id.strip()
    if not value:
        raise ValueError(
            "DRIVE_LINK_OR_ID is empty. Provide a Google Drive share URL or file ID."
        )

    patterns = [
        r"/file/d/([a-zA-Z0-9_-]+)",
        r"[?&]id=([a-zA-Z0-9_-]+)",
        r"/d/([a-zA-Z0-9_-]+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, value)
        if match:
            return match.group(1)

    if re.fullmatch(r"[a-zA-Z0-9_-]{10,}", value):
        return value

    raise ValueError(
        f"Could not extract a valid Google Drive file ID from: {value!r}"
    )


def download_from_google_drive(link_or_id: str, destination: Path) -> Path:
    """Download a video file from Google Drive using gdown."""
    try:
        import gdown
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency 'gdown'. Install it with: pip install gdown"
        ) from exc

    file_id = extract_drive_file_id(link_or_id)
    url = f"https://drive.google.com/uc?id={file_id}"
    print(f"[1/5] Downloading Google Drive file ID: {file_id}")

    try:
        downloaded = gdown.download(url=url, output=str(destination), quiet=False)
    except Exception as exc:
        raise RuntimeError(
            "Failed to download video from Google Drive.\n"
            "Please verify that:\n"
            "  1. The link or file ID is correct.\n"
            "  2. Sharing is set to 'Anyone with the link' -> 'Viewer'.\n"
            "  3. The file is not locked behind an organization login.\n"
            f"Original error: {exc}"
        ) from exc

    if not downloaded or not destination.exists() or destination.stat().st_size == 0:
        raise RuntimeError(
            "Google Drive download produced an empty or missing file.\n"
            "Double-check that the file's sharing permission is set to "
            "'Anyone with the link' (Viewer)."
        )

    # Catch cases where Drive returns an HTML warning/login page instead of MP4
    with destination.open("rb") as f:
        header = f.read(512).lstrip().lower()
    if header.startswith(b"<!doctype html") or header.startswith(b"<html"):
        raise RuntimeError(
            "Google Drive returned an HTML page instead of a video file.\n"
            "This usually means the video is private or restricted. "
            "Set sharing to 'Anyone with the link' (Viewer) and try again."
        )

    size_mb = destination.stat().st_size / (1024 * 1024)
    print(f"      Downloaded {destination.name} ({size_mb:.2f} MB)")
    return destination


def probe_video(video_path: Path) -> dict[str, Any]:
    """Read duration, frame rate, dimensions, and audio presence via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,width,height,r_frame_rate",
        "-of",
        "json",
        str(video_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(result.stdout)

    duration = float(data.get("format", {}).get("duration", 0.0))
    if duration <= 0:
        raise RuntimeError(f"Could not determine a valid duration for {video_path}")

    streams = data.get("streams", [])
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        raise RuntimeError(f"No video stream found in {video_path}")

    fps_raw = video_stream.get("r_frame_rate", "30/1")
    if "/" in fps_raw:
        num, den = fps_raw.split("/", 1)
        fps = float(num) / float(den) if float(den) else 30.0
    else:
        fps = float(fps_raw)
    fps = max(15.0, min(60.0, round(fps, 2)))

    return {
        "duration": duration,
        "fps": fps,
        "width": int(video_stream.get("width", CANVAS_WIDTH)),
        "height": int(video_stream.get("height", CANVAS_HEIGHT)),
        "has_audio": has_audio,
    }


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    """Convert a #RRGGBB hex string to an (R, G, B) tuple."""
    clean = hex_color.strip().lstrip("#")
    if len(clean) != 6:
        raise ValueError(f"Expected 6-digit hex color, got: {hex_color!r}")
    return (int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16))


def hex_to_rgba(hex_color: str, opacity: float = 1.0) -> tuple[int, int, int, int]:
    """Convert a #RRGGBB hex string and 0..1 opacity to an (R, G, B, A) tuple."""
    r, g, b = hex_to_rgb(hex_color)
    alpha = max(0, min(255, int(round(opacity * 255))))
    return (r, g, b, alpha)


def hex_to_ass_color(hex_color: str, opacity: float = 1.0) -> str:
    """Convert a #RRGGBB hex color and opacity (0..1) into ASS &HAABBGGRR&."""
    r, g, b = hex_to_rgb(hex_color)
    # In ASS, alpha 00 is opaque and FF is fully transparent
    alpha = max(0, min(255, int(round((1.0 - opacity) * 255))))
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def hex_to_ass_inline_bgr(hex_color: str) -> str:
    """Convert a #RRGGBB hex color into ASS inline override &HBBGGRR&."""
    r, g, b = hex_to_rgb(hex_color)
    return f"&H{b:02X}{g:02X}{r:02X}&"


def format_ass_timestamp(seconds: float) -> str:
    """Format seconds as ASS timestamp H:MM:SS.cc."""
    total_cs = max(0, int(round(seconds * 100)))
    hours, rem = divmod(total_cs, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def escape_ass_text(text: str) -> str:
    """Escape characters that have special meaning in ASS dialogue lines."""
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")


def parse_keywords(raw_keywords: str) -> set[str]:
    """Parse comma-separated highlight keywords into a lowercase normalized set."""
    if not raw_keywords:
        return set()
    keywords = set()
    for item in raw_keywords.split(","):
        cleaned = re.sub(r"[^\w'-]", "", item.strip().lower())
        if cleaned:
            keywords.add(cleaned)
    return keywords


def highlight_caption_text(
    text: str,
    keywords: set[str],
    primary_hex: str,
    highlight_hex: str,
) -> str:
    """Apply ASS inline color tags to matching keywords inside a caption line."""
    escaped = escape_ass_text(text.strip())
    if not keywords:
        return escaped

    primary_ass = hex_to_ass_inline_bgr(primary_hex)
    highlight_ass = hex_to_ass_inline_bgr(highlight_hex)

    styled_words = []
    for token in escaped.split():
        normalized = re.sub(r"[^\w'-]", "", token.lower())
        if normalized in keywords:
            styled_words.append(f"{{\\c{highlight_ass}}}{token}{{\\c{primary_ass}}}")
        else:
            styled_words.append(token)
    return " ".join(styled_words)


def transcribe_to_chunks(
    video_path: Path,
    max_words_per_chunk: int = 4,
    max_chunk_duration: float = 2.6,
) -> list[dict[str, Any]]:
    """Transcribe speech using faster-whisper (tiny, CPU int8) into short chunks."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError(
            "Missing dependency 'faster-whisper'. "
            "Install it with: pip install faster-whisper"
        ) from exc

    print("[2/5] Transcribing speech with faster-whisper (tiny, CPU int8)...")
    model = WhisperModel("tiny", device="cpu", compute_type="int8")
    segments, info = model.transcribe(
        str(video_path),
        beam_size=1,
        vad_filter=True,
        word_timestamps=True,
    )

    chunks: list[dict[str, Any]] = []
    for segment in segments:
        words = getattr(segment, "words", None)
        if words:
            buffer: list[str] = []
            chunk_start: float | None = None
            chunk_end: float = 0.0

            for word_obj in words:
                word_text = (word_obj.word or "").strip()
                if not word_text:
                    continue

                if chunk_start is None:
                    chunk_start = float(word_obj.start)
                chunk_end = float(word_obj.end)
                buffer.append(word_text)

                duration = chunk_end - chunk_start
                ends_sentence = word_text.endswith((".", "!", "?", ";"))
                if (
                    len(buffer) >= max_words_per_chunk
                    or duration >= max_chunk_duration
                    or ends_sentence
                ):
                    chunks.append(
                        {
                            "start": chunk_start,
                            "end": max(chunk_end, chunk_start + 0.35),
                            "text": " ".join(buffer),
                        }
                    )
                    buffer = []
                    chunk_start = None

            if buffer and chunk_start is not None:
                chunks.append(
                    {
                        "start": chunk_start,
                        "end": max(chunk_end, chunk_start + 0.35),
                        "text": " ".join(buffer),
                    }
                )
        else:
            text = (segment.text or "").strip()
            if text:
                chunks.append(
                    {
                        "start": float(segment.start),
                        "end": float(segment.end),
                        "text": text,
                    }
                )

    print(
        f"      Detected language: {getattr(info, 'language', 'unknown')} | "
        f"Generated {len(chunks)} caption chunks"
    )
    return chunks


def generate_ass_subtitles(
    chunks: list[dict[str, Any]],
    style: dict[str, Any],
    keywords: set[str],
    output_path: Path,
) -> Path:
    """Write an ASS subtitle file styled for 1080x1920 vertical video."""
    font_name = style.get("font_name", "DejaVu Sans")
    font_size = int(style.get("font_size", 68))
    bold = -1 if style.get("bold", True) else 0

    primary_hex = style.get("primary_color", "#FFFFFF")
    highlight_hex = style.get("highlight_color", "#00E5FF")
    bg_enabled = bool(style.get("subtitle_bg_enabled", True))
    bg_hex = style.get("subtitle_bg_color", "#0F172A")
    bg_opacity = float(style.get("subtitle_bg_opacity", 0.72))
    outline_hex = style.get("outline_color", "#000000")
    outline_width = int(style.get("outline_width", 4))
    shadow_depth = int(style.get("shadow_depth", 2))
    border_style = int(style.get("border_style", 3 if bg_enabled else 1))
    margin_v = int(style.get("margin_v", 250))
    margin_h = int(style.get("margin_h", 80))

    primary_ass = hex_to_ass_color(primary_hex, 1.0)
    secondary_ass = hex_to_ass_color(highlight_hex, 1.0)
    if border_style == 3 and bg_enabled:
        outline_ass = hex_to_ass_color(bg_hex, bg_opacity)
        back_ass = hex_to_ass_color(bg_hex, bg_opacity)
    else:
        outline_ass = hex_to_ass_color(outline_hex, 1.0)
        back_ass = hex_to_ass_color("#000000", 0.5)

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {CANVAS_WIDTH}
PlayResY: {CANVAS_HEIGHT}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{font_size},{primary_ass},{secondary_ass},{outline_ass},{back_ass},{bold},0,0,0,100,100,0,0,{border_style},{outline_width},{shadow_depth},2,{margin_h},{margin_h},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    lines = [header]
    for chunk in chunks:
        start_ts = format_ass_timestamp(chunk["start"])
        end_ts = format_ass_timestamp(chunk["end"])
        styled_text = highlight_caption_text(
            chunk["text"], keywords, primary_hex, highlight_hex
        )
        lines.append(f"Dialogue: 0,{start_ts},{end_ts},Default,,0,0,0,,{styled_text}\n")

    output_path.write_text("".join(lines), encoding="utf-8")
    print(f"[3/5] Saved ASS captions to {output_path.relative_to(ROOT_DIR)}")
    return output_path


def load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load DejaVu Sans (installed by fonts-dejavu-core) with safe fallbacks."""
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "DejaVuSans-Bold.ttf",
            "arialbd.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "DejaVuSans.ttf",
            "arial.ttf",
        ]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            continue
    return ImageFont.load_default()


def wrap_text_to_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    """Wrap text cleanly so no line exceeds max_width pixels."""
    words = text.split()
    if not words:
        return ["Watch This Key Point"]

    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines[:3]


def generate_callout_overlay(
    text: str,
    style: dict[str, Any],
    output_path: Path,
) -> Path:
    """Generate a transparent PNG callout card with a directional pointer arrow."""
    card_bg = hex_to_rgba(
        style.get("callout_bg_color", "#0F172A"),
        float(style.get("callout_bg_opacity", 0.92)),
    )
    card_border = hex_to_rgba(style.get("callout_border_color", "#00E5FF"), 1.0)
    text_color = hex_to_rgba(style.get("callout_text_color", "#FFFFFF"), 1.0)
    arrow_color = hex_to_rgba(style.get("callout_arrow_color", "#00E5FF"), 1.0)

    width, height = 760, 260
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    font = load_font(size=42, bold=True)
    badge_font = load_font(size=22, bold=True)

    # Card bounds leaving room below for the directional arrow
    card_box = (20, 20, width - 20, 178)
    draw.rounded_rectangle(
        card_box,
        radius=28,
        fill=card_bg,
        outline=card_border,
        width=6,
    )

    # Small accent pill at the top-left of the card
    badge_text = "KEY POINT"
    badge_box = (48, 36, 202, 70)
    draw.rounded_rectangle(badge_box, radius=12, fill=card_border)
    badge_bbox = draw.textbbox((0, 0), badge_text, font=badge_font)
    badge_tw = badge_bbox[2] - badge_bbox[0]
    badge_th = badge_bbox[3] - badge_bbox[1]
    badge_text_color = (15, 23, 42, 255) if sum(card_border[:3]) > 380 else (255, 255, 255, 255)
    draw.text(
        (
            badge_box[0] + (badge_box[2] - badge_box[0] - badge_tw) / 2,
            badge_box[1] + (badge_box[3] - badge_box[1] - badge_th) / 2 - 2,
        ),
        badge_text,
        font=badge_font,
        fill=badge_text_color,
    )

    # Wrapped callout message centered inside the remaining card space
    lines = wrap_text_to_width(draw, text.strip() or "Watch This Key Point", font, max_width=640)
    line_heights = []
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        line_heights.append(bbox[3] - bbox[1])
    total_text_h = sum(line_heights) + max(0, len(lines) - 1) * 10
    y_cursor = 78 + (90 - total_text_h) / 2

    for line, lh in zip(lines, line_heights):
        bbox = draw.textbbox((0, 0), line, font=font)
        lw = bbox[2] - bbox[0]
        x_pos = (width - lw) / 2
        draw.text((x_pos, y_cursor), line, font=font, fill=text_color)
        y_cursor += lh + 10

    # Directional pointer arrow pointing down-left toward the speaker
    arrow_shaft = [(width // 2, 176), (width // 2 - 28, 224)]
    draw.line(arrow_shaft, fill=arrow_color, width=12)
    arrow_head = [
        (width // 2 - 44, 246),
        (width // 2 - 46, 206),
        (width // 2 - 6, 228),
    ]
    draw.polygon(arrow_head, fill=arrow_color)

    img.save(output_path, format="PNG")
    print(f"[4/5] Generated callout overlay at {output_path.relative_to(ROOT_DIR)}")
    return output_path


def escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape a filesystem path for FFmpeg filter arguments (Windows & Linux)."""
    # Prefer POSIX-style path relative to ROOT_DIR when possible to avoid drive colons
    try:
        rel = path.resolve().relative_to(ROOT_DIR.resolve())
        posix = rel.as_posix()
    except ValueError:
        posix = path.resolve().as_posix()
    return posix.replace(":", r"\:").replace("'", r"\'")


def render_final_video(
    source_path: Path,
    subtitles_path: Path,
    callout_path: Path,
    output_path: Path,
    style: dict[str, Any],
    video_info: dict[str, Any],
    enable_pip: bool,
) -> Path:
    """Render the edited 1080x1920 MP4 with FFmpeg."""
    duration = float(video_info["duration"])
    fps = float(video_info["fps"])
    has_audio = bool(video_info["has_audio"])

    zoom_intensity = max(0.0, min(0.20, float(style.get("zoom_intensity", 0.05))))
    fade_in = max(0.1, min(2.0, float(style.get("fade_in_duration", 0.6))))
    pip_border_hex = style.get("pip_border_color", "#00E5FF").lstrip("#")

    # Callout overlay timing (adapts gracefully to short clips)
    callout_start = min(1.0, max(0.2, duration * 0.12))
    callout_duration = min(4.5, max(1.8, duration * 0.45))
    callout_end = min(duration - 0.1, callout_start + callout_duration)
    callout_fade = 0.35

    sub_escaped = escape_ffmpeg_filter_path(subtitles_path)
    total_frames = max(1, int(round(duration * fps)))

    # Smooth cosine-eased zoom across the clip (d=1 keeps audio & video synced)
    zoom_expr = f"1+{zoom_intensity:.4f}*(0.5-0.5*cos(2*PI*on/{total_frames}))"

    filter_parts: list[str] = []

    # 1. Normalize aspect ratio to 1080x1920 (scale inside + pad), apply zoom & fade-in
    base_chain = (
        f"[0:v]scale={CANVAS_WIDTH}:{CANVAS_HEIGHT}:force_original_aspect_ratio=decrease,"
        f"pad={CANVAS_WIDTH}:{CANVAS_HEIGHT}:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"setsar=1,"
        f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d=1:s={CANVAS_WIDTH}x{CANVAS_HEIGHT}:fps={fps:.2f},"
        f"fade=t=in:st=0:d={fade_in:.2f},"
        f"format=yuv420p"
    )

    if enable_pip:
        filter_parts.append(f"{base_chain},split=2[main_src][pip_src]")
        # 2. Optional PiP mini-window (tightly framed close-up in top-right corner)
        pip_w, pip_h = 270, 480
        border = 6
        filter_parts.append(
            f"[pip_src]crop=iw*0.72:ih*0.72:iw*0.14:ih*0.08,"
            f"scale={pip_w}:{pip_h},"
            f"pad={pip_w + border * 2}:{pip_h + border * 2}:{border}:{border}:color=0x{pip_border_hex}[pip_win]"
        )
        filter_parts.append(
            f"[main_src][pip_win]overlay=x=W-w-44:y=64:"
            f"enable='between(t,0.6,{max(0.7, duration - 0.2):.2f})'[with_pip]"
        )
        current_label = "with_pip"
    else:
        filter_parts.append(f"{base_chain}[main_src]")
        current_label = "main_src"

    # 3. Animated callout card + pointer arrow (gentle slide-in + fade in/out)
    callout_y_expr = (
        f"if(lt(t,{callout_start + 0.35:.2f}),"
        f"170-50*(1-(t-{callout_start:.2f})/0.35),170)"
    )
    filter_parts.append(
        f"[1:v]format=rgba,"
        f"fade=t=in:st={callout_start:.2f}:d={callout_fade:.2f}:alpha=1,"
        f"fade=t=out:st={max(callout_start + callout_fade, callout_end - callout_fade):.2f}:"
        f"d={callout_fade:.2f}:alpha=1[callout_fx]"
    )
    filter_parts.append(
        f"[{current_label}][callout_fx]overlay=x=44:y='{callout_y_expr}':"
        f"enable='between(t,{callout_start:.2f},{callout_end:.2f})'[with_callout]"
    )

    # 4. Burn in ASS subtitles
    filter_parts.append(f"[with_callout]subtitles='{sub_escaped}'[vout]")

    filter_complex = ";".join(filter_parts)

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(source_path),
        "-loop",
        "1",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(callout_path),
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
    ]

    if has_audio:
        cmd.extend(["-map", "0:a?", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"])
    else:
        cmd.append("-an")

    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-shortest",
            str(output_path),
        ]
    )

    print("[5/5] Rendering final vertical video with FFmpeg...")
    try:
        subprocess.run(cmd, cwd=str(ROOT_DIR), check=True)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"FFmpeg render failed with exit code {exc.returncode}") from exc

    size_mb = output_path.stat().st_size / (1024 * 1024)
    print(f"Done! Rendered {output_path.relative_to(ROOT_DIR)} ({size_mb:.2f} MB)")
    return output_path


def main() -> int:
    """Entry point for automated video editing pipeline."""
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    drive_link_or_id = os.getenv("DRIVE_LINK_OR_ID", "").strip()
    edit_style = os.getenv("EDIT_STYLE", "clean_creator").strip() or "clean_creator"
    callout_text = os.getenv("CALLOUT_TEXT", "Watch This Key Point").strip() or "Watch This Key Point"
    raw_keywords = os.getenv("HIGHLIGHT_KEYWORDS", "")
    enable_pip = env_bool("ENABLE_PIP", default=True)

    print("=== Automated Talking-Head Video Editor ===")
    print(f"Style preset : {edit_style}")
    print(f"Callout text : {callout_text}")
    print(f"Keywords     : {raw_keywords or '(none)'}")
    print(f"Enable PiP   : {enable_pip}")

    style = load_style(edit_style)
    keywords = parse_keywords(raw_keywords)

    download_from_google_drive(drive_link_or_id, SOURCE_VIDEO_PATH)
    video_info = probe_video(SOURCE_VIDEO_PATH)
    print(
        f"      Source video: {video_info['width']}x{video_info['height']} | "
        f"{video_info['fps']:.2f} fps | {video_info['duration']:.2f}s | "
        f"audio={video_info['has_audio']}"
    )

    chunks = transcribe_to_chunks(SOURCE_VIDEO_PATH)
    generate_ass_subtitles(chunks, style, keywords, SUBTITLES_PATH)
    generate_callout_overlay(callout_text, style, CALLOUT_PNG_PATH)
    render_final_video(
        source_path=SOURCE_VIDEO_PATH,
        subtitles_path=SUBTITLES_PATH,
        callout_path=CALLOUT_PNG_PATH,
        output_path=OUTPUT_VIDEO_PATH,
        style=style,
        video_info=video_info,
        enable_pip=enable_pip,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"\nERROR: {error}", file=sys.stderr)
        raise SystemExit(1)

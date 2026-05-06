"""Download videos from Douyin / multi-platform using yt-dlp."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def get_ytdlp_cmd():
    """Get yt-dlp command — prefer module, fall back to binary."""
    try:
        subprocess.run([sys.executable, "-m", "yt_dlp", "--version"],
                       capture_output=True, check=True)
        return [sys.executable, "-m", "yt_dlp"]
    except Exception:
        return ["yt-dlp"]


def find_cookies(platform: str) -> str | None:
    """Find browser cookies file for the given platform.

    Priority: env var → Chrome → Safari → Edge
    """
    env_key = f"COOKIES_{platform.upper()}"
    if os.environ.get(env_key):
        return os.environ[env_key]

    # Common cookie locations
    candidates = [
        os.path.expanduser("~/Library/Application Support/Google/Chrome/Default/Cookies"),
        os.path.expanduser("~/Library/Application Support/Google/Chrome/Profile 1/Cookies"),
        os.path.expanduser("~/Library/Containers/com.apple.Safari/Data/Library/Cookies/Cookies.binarycookies"),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def download_blogger(
    url: str,
    platform: str,
    video_dir: str,
    max_videos: int = 50,
) -> list[str]:
    """Download all videos from a blogger's homepage.

    Returns list of paths to newly downloaded video files.
    """
    out_dir = Path(video_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    archive_path = out_dir / "download_archive.txt"

    # Get existing videos before download
    existing = set()
    for f in out_dir.iterdir():
        if f.suffix in (".mp4", ".mkv", ".webm", ".mov", ".flv"):
            existing.add(f.name)

    ytdlp = get_ytdlp_cmd()

    # Build command
    cmd = [
        *ytdlp,
        url,
        "--output", str(out_dir / "%(upload_date)s-%(title).100s-%(id)s.%(ext)s"),
        "--download-archive", str(archive_path),
        "--max-downloads", str(max_videos),
        "--format-sort", "res:720,+codec:avc:m4a",
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--write-info-json",
        "--no-overwrites",
        "--restrict-filenames",
        "--sleep-requests", "2",
        "--sleep-interval", "5",
        "--max-sleep-interval", "15",
        "--ignore-errors",
        "--no-warnings",
    ]

    # Cookies — use browser extraction (Chrome/Safari)
    cookie_file = find_cookies(platform)
    if cookie_file and "Chrome" in cookie_file:
        cmd.extend(["--cookies-from-browser", "chrome"])
    elif cookie_file and "Safari" in cookie_file:
        cmd.extend(["--cookies-from-browser", "safari"])
    else:
        cmd.extend(["--cookies-from-browser", "chrome"])

    print(f"   yt-dlp {' '.join(cmd[2:6])}...")
    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:
        stderr = result.stderr[-500:] if len(result.stderr) > 500 else result.stderr
        print(f"   ⚠️ yt-dlp 警告: {stderr}")

    # Find new videos
    new_videos = []
    for f in out_dir.iterdir():
        if f.suffix in (".mp4", ".mkv", ".webm", ".mov", ".flv"):
            if f.name not in existing:
                new_videos.append(str(f))

    return new_videos


if __name__ == "__main__":
    # Quick test
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--output", "-o", default="./test_videos")
    ap.add_argument("--platform", default="douyin")
    args = ap.parse_args()

    vids = download_blogger(args.url, args.platform, args.output, max_videos=3)
    print(f"Downloaded: {vids}")

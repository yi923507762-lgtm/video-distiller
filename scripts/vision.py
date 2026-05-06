"""Visual description using Claude API (optional phase).

Extracts keyframes at scene changes and sends to Claude Vision for description.
"""

import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def extract_keyframes(
    video_path: str,
    output_dir: str,
    interval: float = 5.0,  # seconds between keyframes
    max_frames: int = 20,
) -> list[dict]:
    """Extract keyframes from video using ffmpeg scene detection.

    Returns list of {time, path} dicts.
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    video_stem = Path(video_path).stem
    frames = []

    # Get video duration
    probe_cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        video_path,
    ]
    result = subprocess.run(probe_cmd, capture_output=True, text=True)
    try:
        duration = float(result.stdout.strip())
    except ValueError:
        return frames

    # Calculate frame timestamps
    num_frames = min(int(duration / interval), max_frames)
    if num_frames < 1:
        num_frames = 1

    for i in range(num_frames):
        t = (i + 0.5) * interval  # mid-interval
        if t >= duration:
            break
        frame_path = out_dir / f"{video_stem}_frame_{i:03d}.jpg"
        cmd = [
            "ffmpeg", "-ss", str(t),
            "-i", video_path,
            "-vframes", "1",
            "-q:v", "2",
            "-y",
            str(frame_path),
        ]
        subprocess.run(cmd, capture_output=True)
        if frame_path.exists():
            frames.append({"time": t, "path": str(frame_path)})

    return frames


def describe_frame(image_path: str, context: str = "") -> str:
    """Describe a single frame using Claude Vision API."""
    api_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
    if not api_key:
        print("   ⚠️ 未设置 ANTHROPIC_API_KEY，跳过视觉描述")
        return ""

    try:
        import urllib.request
    except ImportError:
        return ""

    # Read and encode image
    with open(image_path, "rb") as f:
        img_data = base64.b64encode(f.read()).decode()

    media_type = "image/jpeg"
    if image_path.endswith(".png"):
        media_type = "image/png"

    # Build request
    base_url = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
    if not base_url.endswith("/v1"):
        base_url = base_url.rstrip("/") + "/v1"

    messages = [{
        "role": "user",
        "content": [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": media_type,
                    "data": img_data,
                },
            },
            {
                "type": "text",
                "text": (
                    "用中文简要描述这个视频画面的内容。30字以内。"
                    "描述：人物/场景/动作/文字信息。"
                    f"上下文：{context}"
                ),
            },
        ],
    }]

    body = json.dumps({
        "model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-7"),
        "max_tokens": 100,
        "messages": messages,
    }).encode()

    req = urllib.request.Request(
        f"{base_url}/messages",
        data=body,
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp_data = json.loads(resp.read())
            content = resp_data.get("content", [])
            for block in content:
                if block.get("type") == "text":
                    return block["text"].strip()
    except Exception as e:
        print(f"   ⚠️ 视觉 API 错误: {e}")
    return ""


def add_vision_descriptions(transcript_dir: str) -> None:
    """Add visual descriptions to existing transcripts.

    Reads .transcript.json files, extracts keyframes from corresponding videos,
    sends to Claude Vision, and updates the transcript JSON with visual descriptions.
    """
    transcript_dir = Path(transcript_dir)
    video_dir = transcript_dir / "videos"

    if not video_dir.exists():
        print(f"视频目录不存在: {video_dir}")
        return

    frames_dir = transcript_dir / "_keyframes"
    frames_dir.mkdir(exist_ok=True)

    for json_file in sorted(transcript_dir.glob("*.transcript.json")):
        # Find corresponding video
        video_name = json_file.name.replace(".transcript.json", "")
        video_file = None
        for ext in [".mp4", ".mkv", ".webm", ".mov", ".flv"]:
            candidate = video_dir / (video_name + ext)
            if candidate.exists():
                video_file = candidate
                break

        if not video_file:
            continue

        print(f"   🖼️ {video_name}")

        # Load existing transcript
        transcript = json.loads(json_file.read_text())
        if transcript.get("visual_descriptions"):
            continue  # Already has visual descriptions

        # Extract keyframes
        keyframes = extract_keyframes(str(video_file), str(frames_dir))
        print(f"      提取 {len(keyframes)} 个关键帧")

        # Build context from transcript
        segments = transcript.get("segments", [])
        context_text = " ".join(s.get("text", "") for s in segments[:5])
        context = f"视频内容: {context_text[:200]}"

        # Describe each keyframe
        descriptions = []
        for kf in keyframes:
            ts = format_timestamp_vtt(kf["time"])
            desc = describe_frame(kf["path"], context)
            if desc:
                descriptions.append({"time": kf["time"], "timestamp": ts, "description": desc})
                print(f"      [{ts}] {desc}")
            time.sleep(0.5)  # Rate limit

        if descriptions:
            transcript["visual_descriptions"] = descriptions
            json_file.write_text(json.dumps(transcript, ensure_ascii=False, indent=2))


def format_timestamp_vtt(seconds: float) -> str:
    """Format seconds as [MM:SS]."""
    m = int(seconds // 60)
    s = int(seconds % 60)
    return f"{m:02d}:{s:02d}"

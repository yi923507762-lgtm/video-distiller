# Video Distiller

Download, transcribe, and archive short-video content from Douyin/TikTok into structured Markdown notes.

## Pipeline

| Step | Description |
|------|-------------|
| Scan | Playwright CDP → scroll user page → extract video IDs |
| Download | Navigate to video → extract CDN URL → curl download → ffmpeg merge |
| Transcribe | mlx-whisper (Apple Silicon) → timestamped transcript |
| Vision | Claude API → keyframe descriptions (optional) |
| Format | Obsidian-flavored Markdown with YAML frontmatter |

## Prerequisites

- **Chrome** launched with CDP port 9222:
  ```bash
  # macOS
  /Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome \
    --remote-debugging-port=9222 \
    --user-data-dir=/tmp/chrome-devtools-profile

  # Linux
  google-chrome --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-devtools-profile
  ```
- Chrome logged in to Douyin (for authenticated CDN access)
- **ffmpeg** — audio/video merging
- **mlx-whisper** — local transcription (Apple Silicon only; use `faster-whisper` for other platforms)
- **Python 3.9+** with dependencies:

```bash
pip install playwright
playwright install chromium
```

## Quick Start

```bash
# 1. Add a blogger
python3 distill.py add "BloggerName" https://www.douyin.com/user/MS4wLjAB...

# 2. Scan their page for video IDs
python3 distill.py scan

# 3. Download + transcribe + archive (full pipeline)
python3 distill.py run --max 10

# Or run individual steps:
python3 distill.py download --max 5
python3 distill.py transcribe
python3 distill.py vision        # requires ANTHROPIC_API_KEY
```

## Configuration

Copy `config.example.json` to `config.json` and edit:

```json
{
  "bloggers": [
    {"name": "BloggerName", "url": "https://www.douyin.com/user/...", "platform": "douyin"}
  ],
  "whisper_model": "mlx-community/whisper-small-mlx",
  "vault_path": "/path/to/your/obsidian/vault",
  "output_dir": "raw/transcripts",
  "keep_videos": false,
  "max_videos_per_run": 50
}
```

| Field | Description |
|-------|-------------|
| `bloggers` | Array of {name, url, platform}. Platform: `douyin` or use yt-dlp for others |
| `whisper_model` | mlx-whisper model name. `whisper-small` for good Chinese quality, `whisper-tiny` for speed |
| `vault_path` | Absolute path to your Obsidian vault root |
| `output_dir` | Relative path inside vault for transcript output |
| `keep_videos` | Keep raw video files after processing (default: false) |
| `max_videos_per_run` | Safety limit per `run` command |

## How Douyin CDN Extraction Works

Douyin serves videos in two formats:

| Format | Mechanism | CDN Extraction |
|--------|-----------|----------------|
| **DASH** (newer videos) | Separate video + audio streams, fetched via XHR | `performance.getEntriesByType('resource')` filters `douyinvod` URLs |
| **Combined MP4** (older videos) | Single file embedded in `<video>` element | Falls back to `video.currentSrc` from the DOM |

The `extract_cdn_urls()` function tries strategy 1 first, then falls back to strategy 2.

Once CDN URLs are obtained, `curl` with Referer + User-Agent headers downloads the files directly (bypassing CORS restrictions that prevent in-browser fetch).

## Output Format

```
raw/transcripts/BloggerName/
├── _index.md              ← Blogger metadata index
├── 2026-05-06-Title.md    ← Transcript with frontmatter + timestamps
├── video_ids.txt          ← Cached video ID list from scan
└── videos/                ← Temporary video cache (cleaned after processing)
```

Each transcript note uses Obsidian YAML frontmatter:

```yaml
---
type: transcript
source: "BloggerName"
platform: douyin
url: "https://www.douyin.com/video/123456"
date: 2026-05-06
duration: "02:18"
tags: [topic1, topic2]
---
```

## Deduplication

- `run` and `download` commands scan existing `.md` notes in the output directory
- Extract video IDs from frontmatter `url` fields
- Skip already-archived videos automatically

## Whisper Model Selection

| Model | Size | Chinese Quality | Speed |
|-------|------|-----------------|-------|
| `whisper-tiny` | 74MB | ❌ Poor | ~2s/video |
| `whisper-small` | 481MB | ✅ Good | ~8s/video |
| `whisper-medium` | 1.5GB | ✅✅ Better | ~15s/video |

## Files

```
video-distiller/
├── distill.py              # CLI entry point (scan, download, run, transcribe, vision)
├── config.example.json     # Example configuration
├── scripts/
│   ├── douyin.py           # Playwright CDP → Douyin CDN extraction + curl download
│   ├── download.py         # yt-dlp fallback for other platforms
│   ├── transcribe.py       # mlx-whisper transcription
│   ├── format.py           # Obsidian Markdown formatting
│   ├── vision.py           # Claude API keyframe descriptions
│   └── backfill_backlinks.py # Backfill wiki-link references in existing notes
└── README.md
```

## License

MIT

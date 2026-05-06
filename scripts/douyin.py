"""Douyin video downloader — uses Playwright CDP to control logged-in Chrome.

Douyin serves video and audio as separate DASH streams.
This module:
1. Extracts video IDs from the user page in Chrome (Playwright CDP)
2. For each video: navigates, extracts CDN URLs, downloads via curl
3. Merges video + audio tracks with ffmpeg
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

CDP_URL = "http://127.0.0.1:9222"


# ── Browser connection ─────────────────────────────────────────

async def connect_browser():
    """Connect to existing Chrome via CDP. Fails cleanly if Chrome isn't open."""
    from playwright.async_api import async_playwright

    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.connect_over_cdp(CDP_URL)
        pages = []
        if browser.contexts:
            for ctx in browser.contexts:
                pages.extend(ctx.pages)
        print(f"✅ 已连接 Chrome（{len(browser.contexts)} 个上下文，{len(pages)} 个页面）")
        return pw, browser
    except Exception as e:
        await pw.stop()
        print(f"❌ 无法连接 Chrome。请确保 Chrome 已通过以下方式启动：")
        print(f"   chrome --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-devtools-profile")
        print(f"   错误：{e}")
        sys.exit(1)


async def get_page(browser):
    """Return a Douyin page, the first page, or create a new one."""
    contexts = browser.contexts
    if contexts:
        # Prefer a page already on douyin
        for page in contexts[0].pages:
            try:
                if 'douyin.com' in page.url:
                    return page
            except Exception:
                pass
        # Fall back to first available page
        if contexts[0].pages:
            return contexts[0].pages[0]
        return await contexts[0].new_page()
    raise RuntimeError("No browser context found")


# ── Video ID extraction ────────────────────────────────────────

async def scan_user_page(page, max_scrolls: int = 8) -> list[str]:
    """Extract all video IDs from the current Douyin user page.

    The page must be on a Douyin user page and logged in.
    Scrolls down to lazy-load more videos.
    """
    for i in range(max_scrolls):
        try:
            await page.evaluate("window.scrollBy(0, 3000);")
            await asyncio.sleep(0.8)
        except Exception:
            pass

    # Extract all unique video IDs
    ids_raw = await page.evaluate("""
    (() => {
        var ids = [];
        document.querySelectorAll('a[href*="/video/"]').forEach(function(a) {
            var m = a.href.match(/video\\/(\\d+)/);
            if (m) ids.push(m[1]);
        });
        return ids.filter(function(v,i,a) { return a.indexOf(v) === i; }).join(',');
    })()
    """)
    ids = [x.strip() for x in ids_raw.split(",") if x.strip()]
    return ids


# ── CDN URL extraction ─────────────────────────────────────────

async def extract_cdn_urls(page, video_id: str) -> tuple[str | None, str | None]:
    """Navigate to a video page, extract video and audio CDN URLs.

    Returns (video_url, audio_url). For older Douyin videos that serve a single
    combined MP4, audio_url will be None (no separate audio track needed).

    Strategy:
    1. Navigate, click play to trigger video loading
    2. Try performance.getEntriesByType('resource') for DASH-style streams (newer videos)
    3. If no DASH URLs, fall back to <video> element source (older combined-MP4 videos)
    """
    url = f"https://www.douyin.com/video/{video_id}"

    await page.goto(url, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(3)

    # Click the video to trigger playback and resource loading
    await page.evaluate("""
    (() => {
        var v = document.querySelector('video');
        if (v && v.paused) { v.play().catch(function(){}); }
        // Also try clicking the container
        var container = document.querySelector('.xgplayer') ||
                       document.querySelector('[data-e2e="video-player"]');
        if (container) { container.click(); }
    })()
    """)
    await asyncio.sleep(3)

    # Strategy 1: performance entries (DASH — newer videos have separate audio/video tracks)
    result = await page.evaluate("""
    (() => {
        var entries = performance.getEntriesByType('resource');
        var videoUrl = '', audioUrl = '';
        for (var i = 0; i < entries.length; i++) {
            var e = entries[i];
            if (e.name.indexOf('douyinvod') === -1) continue;
            if (e.name.indexOf('audio') !== -1 && !audioUrl) {
                audioUrl = e.name;
            } else if (e.name.indexOf('audio') === -1 && !videoUrl) {
                videoUrl = e.name;
            }
            if (videoUrl && audioUrl) break;
        }
        return JSON.stringify({ video: videoUrl, audio: audioUrl, source: 'performance' });
    })()
    """)
    try:
        data = json.loads(result)
        if data.get("video"):
            return data.get("video") or None, data.get("audio") or None
    except json.JSONDecodeError:
        pass

    # Strategy 2: <video> element source (combined MP4 — older videos)
    result = await page.evaluate("""
    (() => {
        var videos = document.querySelectorAll('video');
        for (var i = 0; i < videos.length; i++) {
            var v = videos[i];
            // Prefer currentSrc (the actively playing source)
            var src = v.currentSrc || v.src || '';
            if (src && src.indexOf('douyinvod') !== -1) {
                return JSON.stringify({ video: src, audio: '', source: 'video-element' });
            }
            // Check <source> children
            var sources = v.querySelectorAll('source');
            for (var j = 0; j < sources.length; j++) {
                var s = sources[j].src;
                if (s && s.indexOf('douyinvod') !== -1) {
                    return JSON.stringify({ video: s, audio: '', source: 'video-element' });
                }
            }
        }
        return JSON.stringify({ video: '', audio: '', source: 'none' });
    })()
    """)
    try:
        data = json.loads(result)
    except json.JSONDecodeError:
        return None, None
    return data.get("video") or None, data.get("audio") or None


async def extract_video_title(page) -> str:
    """Extract the video title from the current Douyin video page.

    Call after extract_cdn_urls() which already navigates to the page.
    """
    try:
        title = await page.evaluate("""
        (() => {
            var title = '';
            var el = document.querySelector('h1') ||
                     document.querySelector('[data-e2e="video-title"]') ||
                     document.querySelector('.video-info-title');
            if (el) title = el.textContent || el.innerText || '';
            // Remove hashtags for cleaner title
            title = title.replace(/#\\S+/g, '').trim();
            return title || 'Untitled';
        })()
        """)
        title = title.strip()
        # Remove hashtags that might remain
        title = re.sub(r'#\S+', '', title).strip()
        return title if title else "Untitled"
    except Exception:
        return "Untitled"


# ── Download via curl ──────────────────────────────────────────

def download_via_curl(cdn_url: str, output_path: str, timeout: int = 60) -> bool:
    """Download a CDN URL to a local file using curl with browser-mimicking headers.

    Uses Referer + User-Agent to pass CDN authentication.
    Much more reliable than browser fetch (which can't await Promises).
    """
    cmd = [
        "curl", "-s", "-o", output_path,
        "-H", "Referer: https://www.douyin.com/",
        "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36",
        "--max-time", str(timeout),
        "-w", "%{http_code}:%{size_download}",
        cdn_url,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 10)
    # Last line of stdout is the format string: http_code:size
    if result.returncode == 0:
        try:
            code, size = result.stdout.strip().rsplit(":", 1)
            return int(code) == 200 and int(size) > 0
        except ValueError:
            pass
    return False


# ── Merge ──────────────────────────────────────────────────────

def merge_video_audio(
    video_path: str,
    audio_path: str,
    output_path: str,
) -> bool:
    """Merge video and audio tracks with ffmpeg."""
    cmd = [
        "ffmpeg", "-y",
        "-i", video_path,
        "-i", audio_path,
        "-c:v", "copy",
        "-c:a", "aac",
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-shortest",
        output_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    return result.returncode == 0 and os.path.exists(output_path)


# ── Full pipeline ──────────────────────────────────────────────

async def download_douyin_video(
    page,
    video_id: str,
    output_dir: str,
    timeout: int = 60,
) -> str | None:
    """Download a single Douyin video (video + audio, merged).

    1. Navigate to video page in Chrome (Playwright CDP)
    2. Extract video + audio CDN URLs from performance entries
    3. Download both tracks via curl with Referer
    4. Merge with ffmpeg

    Requires an already-connected Playwright page.
    Returns path to the merged mp4 file, or None on failure.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    merged_path = out / f"{video_id}_merged.mp4"
    if merged_path.exists():
        return str(merged_path)

    # 1. Get CDN URLs via Playwright
    video_url, audio_url = await extract_cdn_urls(page, video_id)
    if not video_url:
        print(f"   ⚠️  Failed to get video CDN URL for {video_id}")
        return None

    # Extract title from the already-navigated page
    title = await extract_video_title(page)
    meta = {"title": title, "video_id": video_id}
    meta_path = out / f"{video_id}_meta.json"

    # 2. Download video track via curl
    vid_path = out / f"{video_id}_video.mp4"
    if not vid_path.exists():
        print(f"   📥 下载视频轨...")
        if not download_via_curl(video_url, str(vid_path), timeout=timeout):
            print(f"   ⚠️  Failed to download video track")
            return None
        print(f"   ✅ 视频轨: {os.path.getsize(vid_path) / 1024:.0f}KB")
    else:
        print(f"   ⏭️ 视频轨已存在")

    # 3. Download audio track (if available)
    aud_path = out / f"{video_id}_audio.mp4"
    if audio_url and not aud_path.exists():
        print(f"   📥 下载音频轨...")
        if download_via_curl(audio_url, str(aud_path), timeout=timeout):
            print(f"   ✅ 音频轨: {os.path.getsize(aud_path) / 1024:.0f}KB")
        else:
            print(f"   ⚠️  Failed to download audio track (continuing without)")
            # Remove failed partial download
            try:
                os.remove(str(aud_path))
            except OSError:
                pass

    # 4. Merge or copy
    if aud_path.exists():
        print(f"   🔗 合并音视频...")
        if merge_video_audio(str(vid_path), str(aud_path), str(merged_path)):
            print(f"   ✅ 合并完成: {os.path.getsize(merged_path) / 1024:.0f}KB")
            # Clean up temp files
            try:
                os.remove(str(vid_path))
                os.remove(str(aud_path))
            except OSError:
                pass
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
            return str(merged_path)
        else:
            print(f"   ⚠️  Merge failed, falling back to video-only")
    else:
        print(f"   ⚠️  无音频轨（直接使用视频轨）")

    # Fallback: rename video track as merged
    vid_path.rename(merged_path)

    # Save metadata
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    return str(merged_path)


# ── CLI ────────────────────────────────────────────────────────

if __name__ == "__main__":
    async def _main():
        if len(sys.argv) < 2:
            print("Usage: python douyin.py <video_id> [output_dir]")
            sys.exit(1)

        vid = sys.argv[1]
        out = sys.argv[2] if len(sys.argv) > 2 else "/tmp/douyin_test"

        pw, browser = await connect_browser()
        try:
            page = await get_page(browser)
            path = await download_douyin_video(page, vid, out)
            if path:
                print(f"\n✅ Downloaded: {path}")
            else:
                print(f"\n❌ Failed to download video {vid}")
                sys.exit(1)
        finally:
            await pw.stop()

    asyncio.run(_main())

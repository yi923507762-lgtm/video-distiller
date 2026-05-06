"""Video Distiller — 视频博主内容蒸馏管线。

下载 → 转录 → 视觉描述 → Obsidian 入库。

Supported platforms:
- douyin: Playwright CDP controls logged-in Chrome → extract CDN → download → merge
- other: yt-dlp download (fallback)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

SKILL_DIR = Path(__file__).parent
CONFIG_PATH = SKILL_DIR / "config.json"
SCRIPTS_DIR = SKILL_DIR / "scripts"

sys.path.insert(0, str(SCRIPTS_DIR))


def _get_existing_video_ids(output_dir: Path) -> set[str]:
    """Scan existing .md notes to find already-imported video IDs.

    Parses frontmatter ``url`` field (e.g. https://www.douyin.com/video/12345)
    from every note in *output_dir* and returns a set of video IDs that have
    already been transcribed and saved.
    """
    existing: set[str] = set()
    if not output_dir.exists():
        return existing
    for md_file in output_dir.glob("*.md"):
        if md_file.name.startswith("_"):
            continue
        try:
            content = md_file.read_text(encoding="utf-8")
            for m in re.finditer(
                r'url:\s*"https?://[^"]*?(?:video|note)/(\d+)"',
                content,
            ):
                existing.add(m.group(1))
        except Exception:
            pass
    return existing


def load_config() -> dict:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text())
    return {
        "bloggers": [],
        "whisper_model": "mlx-community/whisper-tiny",
        "vault_path": str(Path(__file__).parent.parent.parent.parent),
        "output_dir": "raw/transcripts",
        "keep_videos": False,
        "max_videos_per_run": 50,
    }


def save_config(cfg: dict):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))


# ── Commands ───────────────────────────────────────────────────

def cmd_add(args):
    cfg = load_config()
    name = args.name
    url = args.url
    platform = args.platform or "douyin"

    for b in cfg["bloggers"]:
        if b["url"] == url:
            print(f"博主 '{b['name']}' 已存在（{url}）")
            return

    cfg["bloggers"].append({"name": name, "url": url, "platform": platform})
    save_config(cfg)
    print(f"✅ 已添加博主: {name} ({platform})")


def cmd_list(args):
    cfg = load_config()
    if not cfg["bloggers"]:
        print("暂无跟踪博主。用 `add` 命令添加。")
        return
    for i, b in enumerate(cfg["bloggers"]):
        print(f"  [{i}] {b['name']} — {b['platform']} — {b['url']}")


# ── Browser commands (async, need Playwright CDP) ──────────────


async def _browser_scan(args):
    """Extract video IDs from the Douyin user page via Playwright CDP."""
    from douyin import connect_browser, get_page, scan_user_page

    cfg = load_config()
    bloggers = cfg["bloggers"]
    if not bloggers:
        print("未找到博主。先用 `add` 添加。")
        return
    blogger = bloggers[0]  # Default to first blogger

    print(f"🔍 从 Chrome 提取视频列表: {blogger['name']}")

    pw, browser = await connect_browser()
    try:
        page = await get_page(browser)
        # Navigate to user page
        print(f"   导航到 {blogger['url']}...")
        await page.goto(blogger["url"], wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2)
        ids = await scan_user_page(page, max_scrolls=8)
    finally:
        await pw.stop()

    print(f"   ✅ 找到 {len(ids)} 条视频")

    if not ids:
        return

    # Save IDs
    vault = Path(load_config()["vault_path"])
    cfg = load_config()
    bloggers = cfg["bloggers"]
    blogger = bloggers[0] if bloggers else {"name": "钟老师"}

    out_dir = vault / cfg["output_dir"] / blogger["name"]
    out_dir.mkdir(parents=True, exist_ok=True)

    ids_file = out_dir / "video_ids.txt"
    ids_file.write_text("\n".join(ids))
    print(f"   💾 已保存: {ids_file}")


async def _browser_download(args):
    """Download videos using Playwright CDP approach."""
    from douyin import connect_browser, get_page, download_douyin_video

    cfg = load_config()
    vault = Path(cfg["vault_path"])

    # Get blogger
    bloggers = cfg["bloggers"]
    if args.blogger:
        bloggers = [b for b in bloggers if b["name"] == args.blogger]
    if not bloggers:
        print("未找到博主。先用 `add` 添加。")
        return

    blogger = bloggers[0]
    out_dir = vault / cfg["output_dir"] / blogger["name"]
    video_dir = out_dir / "videos"
    video_dir.mkdir(parents=True, exist_ok=True)

    # Get video IDs
    ids_file = out_dir / "video_ids.txt"
    if ids_file.exists():
        ids = [l.strip() for l in ids_file.read_text().splitlines() if l.strip()]
        print(f"📋 从 {ids_file} 读取 {len(ids)} 条视频 ID")
    else:
        print("没有 video_ids.txt，先运行 `scan` 提取视频列表")
        return

    # Dedup: skip videos already imported as notes
    existing_ids = _get_existing_video_ids(out_dir)
    if existing_ids:
        ids_before = len(ids)
        ids = [vid for vid in ids if vid not in existing_ids]
        skipped = ids_before - len(ids)
        if skipped:
            print(f"⏭️ 跳过 {skipped} 条已入库的视频")

    if not ids:
        print("✅ 没有新视频需要下载")
        return

    # Apply limit
    max_videos = cfg.get("max_videos_per_run", 50)
    if args.max_:
        max_videos = args.max_
    ids = ids[:max_videos]

    print(f"📥 下载 {len(ids)} 条视频...\n")

    pw, browser = await connect_browser()
    try:
        page = await get_page(browser)

        downloaded = []
        for i, vid in enumerate(ids):
            merged = video_dir / f"{vid}_merged.mp4"
            if merged.exists():
                print(f"   [{i+1}/{len(ids)}] {vid} ⏭️ 已有")
                downloaded.append(str(merged))
                continue

            print(f"   [{i+1}/{len(ids)}] {vid}")
            result = await download_douyin_video(page, vid, str(video_dir))
            if result:
                downloaded.append(result)
            else:
                print(f"   ❌ 下载失败")

            # Brief pause between videos to avoid rate limiting
            if i < len(ids) - 1:
                time.sleep(2)
    finally:
        await pw.stop()

    print(f"\n✅ 下载完成: {len(downloaded)}/{len(ids)}")


async def _browser_run(args):
    """Full pipeline: download (via Playwright CDP) → transcribe → format."""
    from douyin import connect_browser, get_page, download_douyin_video

    cfg = load_config()
    vault = Path(cfg["vault_path"])

    bloggers = cfg["bloggers"]
    if args.blogger:
        bloggers = [b for b in bloggers if b["name"] == args.blogger]
        if not bloggers:
            print(f"未找到博主: {args.blogger}")
            return

    from transcribe import transcribe_blogger
    from format import format_blogger

    for blogger in bloggers:
        print(f"\n{'='*60}")
        print(f"🎬 处理: {blogger['name']} ({blogger['platform']})")
        print(f"{'='*60}")

        output_dir = vault / cfg["output_dir"] / blogger["name"]
        video_dir = output_dir / "videos"

        # Step 1: Download
        if blogger["platform"] == "douyin":
            print("\n📥 下载 (Douyin / Playwright CDP)...")

            ids_file = output_dir / "video_ids.txt"
            if not ids_file.exists():
                print("   没有 video_ids.txt。请先运行 `scan` 提取视频列表。")
                print("   用法: python3 distill.py scan")
                continue

            ids = [l.strip() for l in ids_file.read_text().splitlines() if l.strip()]

            # Dedup: skip videos already imported as notes
            existing_ids = _get_existing_video_ids(output_dir)
            if existing_ids:
                before = len(ids)
                ids = [vid for vid in ids if vid not in existing_ids]
                skipped = before - len(ids)
                if skipped:
                    print(f"   ⏭️ 跳过 {skipped} 条已入库")

            if not ids:
                print("   ✅ 全部已入库，无需下载")
                continue

            max_videos = args.max_ or cfg.get("max_videos_per_run", 5)
            ids = ids[:max_videos]

            pw, browser = await connect_browser()
            try:
                page = await get_page(browser)

                new_videos = []
                for i, vid in enumerate(ids):
                    merged = video_dir / f"{vid}_merged.mp4"
                    if merged.exists():
                        print(f"   [{i+1}/{len(ids)}] {vid} ⏭️ 已有")
                        new_videos.append(str(merged))
                        continue

                    print(f"   [{i+1}/{len(ids)}] {vid}")
                    result = await download_douyin_video(page, vid, str(video_dir))
                    if result:
                        new_videos.append(result)
                    if i < len(ids) - 1:
                        time.sleep(2)
            finally:
                await pw.stop()

            print(f"   新增: {len(new_videos)} 个视频")
        else:
            print("\n📥 下载 (yt-dlp)...")
            from download import download_blogger

            video_dir.mkdir(parents=True, exist_ok=True)
            new_videos = download_blogger(
                url=blogger["url"],
                platform=blogger["platform"],
                video_dir=str(video_dir),
                max_videos=args.max_ or cfg.get("max_videos_per_run", 5),
            )
            print(f"   新增: {len(new_videos)} 个视频")

        if not new_videos:
            print("   没有新视频，跳过转录。")
            continue

        # Step 2: Transcribe
        print("\n🎙️ 转录...")
        transcripts = transcribe_blogger(
            video_dir=str(video_dir),
            model=cfg["whisper_model"],
        )
        print(f"   完成: {len(transcripts)} 条转录")

        # Step 3: Format & save
        print("\n📝 生成笔记...")
        format_blogger(
            blogger=blogger,
            transcripts=transcripts,
            output_dir=str(output_dir),
            vault_path=cfg["vault_path"],
        )

        # Cleanup
        if not cfg.get("keep_videos"):
            import shutil
            for v in new_videos:
                try:
                    os.remove(v)
                except OSError:
                    pass
            print("   🗑️ 原始视频已清理")


# ── Sync command wrappers ─────────────────────────────────────


def cmd_scan(args):
    asyncio.run(_browser_scan(args))


def cmd_download(args):
    asyncio.run(_browser_download(args))


def cmd_run(args):
    asyncio.run(_browser_run(args))


def cmd_transcribe(args):
    cfg = load_config()
    bloggers = cfg["bloggers"]
    if args.blogger:
        bloggers = [b for b in bloggers if b["name"] == args.blogger]

    from transcribe import transcribe_blogger

    for blogger in bloggers:
        vault = Path(cfg["vault_path"])
        video_dir = vault / cfg["output_dir"] / blogger["name"] / "videos"
        if not video_dir.exists():
            print(f"视频目录不存在: {video_dir}")
            continue
        print(f"转录: {blogger['name']}")
        transcribe_blogger(str(video_dir), cfg["whisper_model"])


def cmd_vision(args):
    cfg = load_config()
    bloggers = cfg["bloggers"]
    if args.blogger:
        bloggers = [b for b in bloggers if b["name"] == args.blogger]

    from vision import add_vision_descriptions

    for blogger in bloggers:
        vault = Path(cfg["vault_path"])
        output_dir = vault / cfg["output_dir"] / blogger["name"]
        if not output_dir.exists():
            continue
        print(f"视觉描述: {blogger['name']}")
        add_vision_descriptions(str(output_dir))


def main():
    parser = argparse.ArgumentParser(description="Video Distiller — 视频内容蒸馏管线")
    sub = parser.add_subparsers(dest="command")

    # add
    p_add = sub.add_parser("add", help="添加博主")
    p_add.add_argument("name", help="博主名称")
    p_add.add_argument("url", help="博主主页 URL")
    p_add.add_argument("--platform", default="douyin", help="平台（默认 douyin）")

    # list
    sub.add_parser("list", help="列出已跟踪博主")

    # scan — Playwright CDP: extract video IDs from Chrome
    sub.add_parser("scan", help="从 Chrome 提取视频 ID 列表（Douyin，Playwright CDP）")

    # download — Download videos
    p_dl = sub.add_parser("download", help="仅下载视频")
    p_dl.add_argument("--blogger", help="指定博主名称")
    p_dl.add_argument("--max", dest="max_", type=int, help="最大下载数量")

    # run
    p_run = sub.add_parser("run", help="运行全管线")
    p_run.add_argument("--blogger", help="指定博主名称")
    p_run.add_argument("--max", dest="max_", type=int, help="最大处理数量")

    # transcribe
    p_ts = sub.add_parser("transcribe", help="仅转录")
    p_ts.add_argument("--blogger", help="指定博主名称")

    # vision
    p_vis = sub.add_parser("vision", help="仅视觉描述")
    p_vis.add_argument("--blogger", help="指定博主名称")

    args = parser.parse_args()

    if args.command == "add":
        cmd_add(args)
    elif args.command == "list":
        cmd_list(args)
    elif args.command == "scan":
        cmd_scan(args)
    elif args.command == "download":
        cmd_download(args)
    elif args.command == "run":
        cmd_run(args)
    elif args.command == "transcribe":
        cmd_transcribe(args)
    elif args.command == "vision":
        cmd_vision(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

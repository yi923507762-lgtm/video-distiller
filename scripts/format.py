"""Format transcripts as Obsidian Markdown notes."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path


# ── Concept auto-linking ──────────────────────────────────────────
#
# Concept matching strategy:
#   1. Exact title match (concept page name appears verbatim) → instant hit
#   2. IDF-filtered signature term overlap → require ≥5 hits OR ≥15% ratio
#
# Signature terms are extracted from bold (**), Chinese-quoted (「」),
# and content-bearing 3-4 char n-grams from concept page bodies.
# Generic n-grams (appearing in >2 concept pages) are filtered out
# via IDF to prevent false matches (e.g. fitness terms matching
# TikTok transcripts purely by chance).

from collections import Counter


def _load_known_concepts(
    vault_path: str,
) -> tuple[dict[str, str], dict[str, set[str]]]:
    """Scan wiki/concepts/ for known concept pages.

    Returns:
    - *wikilinks*: ``{concept_name: wikilink}``
    - *signatures*: ``{concept_name: set of IDF-filtered key phrases}``
      Only distinctive terms (appearing in ≤2 concept pages) are kept,
      plus all bold/quoted terms from each page.
    """
    concepts_dir = Path(vault_path) / "wiki" / "concepts"
    if not concepts_dir.exists():
        return {}, {}

    # Pass 1: collect raw terms + global DF
    raw_signatures: dict[str, set[str]] = {}
    global_df: Counter[str] = Counter()

    for md_file in concepts_dir.glob("*.md"):
        full_name = md_file.stem
        terms = _extract_raw_terms(md_file)
        raw_signatures[full_name] = terms
        for t in terms:
            global_df[t] += 1

    # Pass 2: filter to distinctive terms (DF ≤ 2) + always keep bold/quoted
    wikilinks: dict[str, str] = {}
    signatures: dict[str, set[str]] = {}

    for md_file in concepts_dir.glob("*.md"):
        full_name = md_file.stem
        wikilinks[full_name] = f"[[wiki/concepts/{full_name}]]"

        raw = raw_signatures[full_name]
        filtered: set[str] = set()
        for term in raw:
            if _is_emphasized_term(term, md_file) or global_df.get(term, 0) <= 2:
                filtered.add(term)
        signatures[full_name] = filtered

    return wikilinks, signatures


def _is_emphasized_term(term: str, concept_path: Path) -> bool:
    """Check if *term* appears as bold or 「quoted」 in the concept page."""
    try:
        content = concept_path.read_text(encoding="utf-8")
    except Exception:
        return False
    if content.startswith("---"):
        end = content.find("---", 3)
        if end != -1:
            content = content[end + 3:]

    for m in re.finditer(r"\*\*(.+?)\*\*", content):
        if term in m.group(1):
            return True
    for m in re.finditer(r"[「『]([^」』]+)[」『]", content):
        if term in m.group(1):
            return True
    return False


def _extract_raw_terms(concept_path: Path) -> set[str]:
    """Extract raw candidate terms from a concept page body."""
    try:
        content = concept_path.read_text(encoding="utf-8")
    except Exception:
        return set()
    if content.startswith("---"):
        end = content.find("---", 3)
        if end != -1:
            content = content[end + 3:]

    terms: set[str] = set()

    # 1. Bold terms
    for m in re.finditer(r"\*\*(.+?)\*\*", content):
        term = m.group(1).strip()
        if 2 <= len(term) <= 20:
            terms.add(term)

    # 2. Chinese-quoted terms
    for m in re.finditer(r"[「『]([^」』]+)[」『]", content):
        term = m.group(1).strip()
        if 2 <= len(term) <= 20:
            terms.add(term)

    # 3. Content-bearing n-grams from body (3-4 char, skip headers/blockquotes)
    for line in content.split("\n"):
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and not stripped.startswith(">"):
            chinese = re.sub(r"[^一-鿿]", "", stripped)
            for span in (3, 4):
                for i in range(len(chinese) - span + 1):
                    terms.add(chinese[i : i + span])

    return terms


def _find_concepts_in_text(
    text: str,
    wikilinks: dict[str, str],
    signatures: dict[str, set[str]],
) -> list[str]:
    """Return wikilinks for concepts whose signatures appear in *text*.

    Two-level matching:
    1. **Exact title match** – concept title or core part appears verbatim.
    2. **Signature overlap** – ≥5 distinctive terms OR ≥15% of signature
       terms appear in the text.  IDF filtering ensures only distinctive
       n-grams are counted, avoiding false matches from generic words.
    """
    matched: list[str] = []

    for full_name, wikilink in wikilinks.items():
        # Level 1: exact title match
        if full_name in text:
            matched.append(wikilink)
            continue

        core = re.sub(r"^(TikTok |GMV Max )", "", full_name)
        if len(core) >= 3 and core in text:
            matched.append(wikilink)
            continue

        # Level 2: signature term overlap (IDF-filtered)
        sig_terms = signatures.get(full_name, set())
        if not sig_terms:
            continue

        hits = sum(1 for t in sig_terms if t in text)
        hit_ratio = hits / max(len(sig_terms), 1)
        if hits >= 5 or hit_ratio >= 0.15:
            matched.append(wikilink)

    return matched

def format_timestamp(seconds: float) -> str:
    """Convert seconds to [MM:SS]."""
    m = int(seconds // 60)
    s = int(seconds % 60)
    return f"{m:02d}:{s:02d}"


def slugify(text: str) -> str:
    """Create a safe filename from text."""
    text = re.sub(r'[\\/*?:"<>|]', "", text)
    text = re.sub(r'\s+', '-', text)
    return text[:60]


def load_info_json(video_dir: Path, video_filename: str) -> dict | None:
    """Load the yt-dlp .info.json for a video."""
    stem = video_filename.rsplit(".", 1)[0]
    # Strip _merged suffix for lookup
    stem_clean = re.sub(r'_merged$', '', stem)
    info_path = video_dir / f"{stem}.info.json"
    if info_path.exists():
        try:
            return json.loads(info_path.read_text())
        except json.JSONDecodeError:
            pass
    # Try the clean stem too
    info_path = video_dir / f"{stem_clean}.info.json"
    if info_path.exists():
        try:
            return json.loads(info_path.read_text())
        except json.JSONDecodeError:
            pass
    return None


def load_meta_json(video_dir: Path, video_filename: str) -> dict | None:
    """Load the Douyin JXA .meta.json for a video."""
    stem = video_filename.rsplit(".", 1)[0]
    stem_clean = re.sub(r'_merged$', '', stem)
    for s in (stem, stem_clean):
        meta_path = video_dir / f"{s}_meta.json"
        if meta_path.exists():
            try:
                return json.loads(meta_path.read_text())
            except json.JSONDecodeError:
                pass
    return None


def generate_note(
    video_filename: str,
    transcript: dict | None,
    blogger: dict,
    video_dir: Path,
    output_dir: Path,
    vault_path: str = "",
) -> str | None:
    """Generate a single Obsidian note from a transcript.

    Returns the file path if created.
    """
    if not transcript:
        return None

    # Load metadata from yt-dlp info.json (or Douyin meta.json)
    info = load_info_json(video_dir, video_filename)
    meta = load_meta_json(video_dir, video_filename) if not info else None

    title = ""
    upload_date = ""
    url = ""
    duration = transcript.get("duration", 0)
    description = ""

    if info:
        title = info.get("title", "") or info.get("fulltitle", "")
        title = re.sub(r'#\S+', '', title).strip()
        upload_date = info.get("upload_date", "")
        url = info.get("webpage_url", "") or info.get("original_url", "")
        description = info.get("description", "") or ""

    if not title and meta:
        title = meta.get("title", "")
        video_id = meta.get("video_id", "")
        url = f"https://www.douyin.com/video/{video_id}" if video_id else ""

    if not title:
        title = video_filename.rsplit(".", 1)[0]
        # Strip _merged suffix from Douyin JXA downloads
        title = re.sub(r'_merged$', '', title)
        # Try to extract date from yt-dlp filename format
        date_match = re.match(r'(\d{8})-(.*?)-[\w-]+$', title)
        if date_match:
            upload_date = date_match.group(1)
            title = date_match.group(2)

    # Format date — use today as fallback for JXA downloads
    if upload_date and len(upload_date) == 8:
        date_display = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]}"
    elif not upload_date:
        date_display = datetime.now().strftime("%Y-%m-%d")

    # Build transcript text with timestamps
    transcript_lines = []
    segments = transcript.get("segments", [])
    current_minute = -1
    for seg in segments:
        start = seg["start"]
        text = seg["text"].strip()
        if not text:
            continue

        ts = format_timestamp(start)
        # Add minute markers
        minute = int(start // 60)
        if minute != current_minute:
            current_minute = minute
            transcript_lines.append("")
            transcript_lines.append(f"### {format_timestamp(minute * 60)}")

        transcript_lines.append(f"[{ts}] {text}")

    # Build visual descriptions
    vision_lines = []
    visual_descs = transcript.get("visual_descriptions", [])
    if visual_descs:
        vision_lines.append("## 画面描述\n")
        for vd in visual_descs:
            ts = vd.get("timestamp", format_timestamp(vd["time"]))
            vision_lines.append(f"[{ts}] {vd['description']}")

    # Estimate topics / tags from content
    full_text = transcript.get("full_text", "")
    topics = extract_topics(full_text)

    # Build frontmatter
    blogger_name = blogger.get("name", "")
    platform = blogger.get("platform", "douyin")

    frontmatter = f"""---
type: transcript
source: "{blogger_name}"
platform: {platform}
url: "{url}"
date: {date_display}
duration: "{format_timestamp(duration)}"
tags: [{', '.join(topics)}]
---

# {title}

"""

    # Build final markdown
    body = "\n".join(transcript_lines)
    vision = "\n".join(vision_lines)

    markdown = frontmatter
    if vision:
        markdown += vision + "\n\n"
    markdown += "## 逐字稿\n\n" + body

    if description:
        markdown += f"\n\n---\n\n## 原始描述\n\n{description}"

    # ── Backlinks for Obsidian graph ────────────────────────────
    entity_name = blogger.get("name", "")
    source_name = f"{entity_name}-视频逐字稿"  # matches wiki page naming convention
    backlinks: list[str] = []
    backlinks.append(f"- 博主：[[wiki/entities/{entity_name}]]")
    backlinks.append("- 领域：[[wiki/areas/tiktok-ecommerce]]")
    backlinks.append(f"- 来源：[[wiki/sources/{source_name}]]")
    backlinks.append(f"- 摘要：[[wiki/summaries/{source_name}]]")

    # Auto-detect concept links from transcript text
    if vault_path:
        wikilinks, signatures = _load_known_concepts(vault_path)
        matched = _find_concepts_in_text(full_text, wikilinks, signatures)
        if matched:
            backlinks.append("- 提及概念：")
            for m in matched:
                backlinks.append(f"  - {m}")

    markdown += "\n\n---\n\n## 关联\n\n" + "\n".join(backlinks) + "\n"

    # Write file
    filename = f"{date_display}-{slugify(title)}.md"
    filepath = output_dir / filename
    filepath.parent.mkdir(parents=True, exist_ok=True)
    filepath.write_text(markdown)
    return str(filepath)


def extract_topics(text: str, max_topics: int = 5) -> list[str]:
    """Extract rough topics from text using keyword frequency.

    This is a simple heuristic. For production, use AI-based topic extraction.
    """
    # Common Chinese stopwords
    stopwords = set("的了吗呢啊吧是我不你他也这那在一有和就都")

    # Tokenize by removing stopwords and splitting
    words = text.replace("\n", " ").split(" ")
    # Chinese char bigrams as rough tokens
    chinese_text = re.sub(r'[^一-鿿]', '', text)
    bigrams = {}
    for i in range(len(chinese_text) - 1):
        bigram = chinese_text[i:i+2]
        if bigram[0] not in stopwords and bigram[1] not in stopwords:
            bigrams[bigram] = bigrams.get(bigram, 0) + 1

    # Sort by frequency
    sorted_bigrams = sorted(bigrams.items(), key=lambda x: -x[1])[:max_topics * 2]

    # Filter meaningful ones
    topics = []
    for bigram, count in sorted_bigrams:
        if len(topics) >= max_topics:
            break
        if count >= 3:
            topics.append(bigram)

    return topics


def generate_index(blogger: dict, output_dir: Path, notes: list[str]) -> str:
    """Generate an _index.md for the blogger."""
    blogger_name = blogger.get("name", "")
    platform = blogger.get("platform", "douyin")

    lines = [
        "---",
        f"type: index",
        f"source: \"{blogger_name}\"",
        f"platform: {platform}",
        "tags: [transcript, video]",
        "---",
        "",
        f"# {blogger_name} · 视频逐字稿",
        "",
        f"平台: {platform}",
        f"已转录: {len(notes)} 条",
        "",
        "## 视频列表",
        "",
    ]

    for note_path in sorted(notes):
        note_name = Path(note_path).stem
        lines.append(f"- [[{output_dir.name}/{Path(note_path).name}|{note_name}]]")

    index_path = output_dir / "_index.md"
    index_path.write_text("\n".join(lines))
    return str(index_path)


def format_blogger(
    blogger: dict,
    transcripts: dict,
    output_dir: str,
    vault_path: str,
) -> list[str]:
    """Generate Obsidian notes for all transcripts of a blogger.

    Returns list of created file paths.
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    vault = Path(vault_path)
    video_dir = out_dir / "videos"

    notes = []
    for video_filename, transcript in transcripts.items():
        note_path = generate_note(
            video_filename,
            transcript,
            blogger,
            video_dir,
            out_dir,
            vault_path=vault_path,
        )
        if note_path:
            notes.append(note_path)
            print(f"   📝 {Path(note_path).name}")

    # Generate index
    if notes:
        index_path = generate_index(blogger, out_dir, notes)
        print(f"   📋 {Path(index_path).name}")

    return notes


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("transcript_dir")
    ap.add_argument("--blogger-name", default="Test")
    ap.add_argument("--platform", default="douyin")
    args = ap.parse_args()

    td = Path(args.transcript_dir)
    blogger = {"name": args.blogger_name, "platform": args.platform}

    # Load all transcripts
    transcripts = {}
    for jf in sorted(td.glob("*.transcript.json")):
        try:
            transcripts[jf.name] = json.loads(jf.read_text())
        except json.JSONDecodeError:
            pass

    notes = format_blogger(blogger, transcripts, str(td), str(td.parent.parent))
    print(f"\n生成 {len(notes)} 条笔记")

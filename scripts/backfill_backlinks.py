#!/usr/bin/env python3
"""Backfill existing transcript notes with wikilinks for Obsidian graph.

Uses signature-term overlap with IDF filtering — only n-grams that are
distinctive to a concept (appear in ≤2 concept pages) are used for matching.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path


# ── Concept loading ─────────────────────────────────────────────

def _load_known_concepts(
    vault_path: str,
) -> tuple[dict[str, str], dict[str, set[str]]]:
    """Returns (wikilinks, signatures) for all concept pages.

    Signature terms are filtered by IDF: only terms that appear in ≤2
    concept pages are kept, so generic Chinese words don't cause
    false matches (e.g. fitness terms matching TikTok transcripts).
    """
    concepts_dir = Path(vault_path) / "wiki" / "concepts"
    if not concepts_dir.exists():
        return {}, {}

    # Pass 1: collect raw signature terms per concept + global DF
    raw_signatures: dict[str, set[str]] = {}
    global_df: Counter[str] = Counter()

    for md_file in concepts_dir.glob("*.md"):
        full_name = md_file.stem
        terms = _extract_raw_terms(md_file)
        raw_signatures[full_name] = terms
        for t in terms:
            global_df[t] += 1

    # Pass 2: filter to distinctive terms (DF ≤ 2) + always keep bold terms
    wikilinks: dict[str, str] = {}
    signatures: dict[str, set[str]] = {}

    for md_file in concepts_dir.glob("*.md"):
        full_name = md_file.stem
        wikilinks[full_name] = f"[[wiki/concepts/{full_name}]]"

        raw = raw_signatures[full_name]
        filtered: set[str] = set()
        for term in raw:
            # Keep bold/quoted terms always (they're intentionally chosen)
            # For n-grams, only keep distinctive ones (DF ≤ 2)
            if _is_emphasized_term(term, md_file) or global_df.get(term, 0) <= 2:
                filtered.add(term)

        signatures[full_name] = filtered

    return wikilinks, signatures


def _is_emphasized_term(term: str, concept_path: Path) -> bool:
    """Check if *term* appears as bold or quoted in the concept page."""
    try:
        content = concept_path.read_text(encoding="utf-8")
    except Exception:
        return False

    # Strip frontmatter
    if content.startswith("---"):
        end = content.find("---", 3)
        if end != -1:
            content = content[end + 3:]

    # Check bold
    for m in re.finditer(r"\*\*(.+?)\*\*", content):
        if term in m.group(1):
            return True
    # Check Chinese quotes
    for m in re.finditer(r"[「『]([^」』]+)[」『]", content):
        if term in m.group(1):
            return True

    return False


def _extract_raw_terms(concept_path: Path) -> set[str]:
    """Extract raw candidate terms from a concept page."""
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

    # 3. Content-bearing n-grams from body (skip headers/blockquotes)
    for line in content.split("\n"):
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and not stripped.startswith(">"):
            chinese = re.sub(r"[^一-鿿]", "", stripped)
            for span in (3, 4):  # Only 3-4 char n-grams (2-char too generic)
                for i in range(len(chinese) - span + 1):
                    terms.add(chinese[i : i + span])

    return terms


def _find_concepts_in_text(
    text: str,
    wikilinks: dict[str, str],
    signatures: dict[str, set[str]],
) -> list[str]:
    """Match concepts against text using title + signature overlap."""
    matched: list[str] = []
    text_len = len(text)

    for full_name, wikilink in wikilinks.items():
        # Level 1: exact title match (high precision)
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
        # Require meaningful ratio or absolute count
        hit_ratio = hits / max(len(sig_terms), 1)
        if hits >= 5 or hit_ratio >= 0.15:
            matched.append(wikilink)

    return matched


# ── Note processing ─────────────────────────────────────────────

def extract_transcript_text(content: str) -> str:
    m = re.search(r'## 逐字稿\n\n(.*?)(?:\n\n---\n\n## 原始描述|\Z)',
                  content, re.DOTALL)
    if m:
        return m.group(1)
    return ""


def backfill_note(
    filepath: Path,
    wikilinks: dict[str, str],
    signatures: dict[str, set[str]],
    entity_name: str = "钟老师",
) -> tuple[bool, int]:
    """Add/update a ## 关联 section. Returns (was_updated, num_concepts)."""
    content = filepath.read_text(encoding="utf-8")

    # Check completeness
    has_source = "来源：" in content
    has_summary = "摘要：" in content

    # Strip existing ## 关联 section
    for marker in ("\n\n---\n\n## 关联", "\n## 关联"):
        if marker in content:
            content = content[: content.index(marker)]
            break

    transcript_text = extract_transcript_text(content)

    # Build backlinks
    source_name = f"{entity_name}-视频逐字稿"
    backlinks: list[str] = []
    backlinks.append(f"- 博主：[[wiki/entities/{entity_name}]]")
    backlinks.append("- 领域：[[wiki/areas/tiktok-ecommerce]]")
    backlinks.append(f"- 来源：[[wiki/sources/{source_name}]]")
    backlinks.append(f"- 摘要：[[wiki/summaries/{source_name}]]")

    matched = _find_concepts_in_text(transcript_text, wikilinks, signatures)
    if matched:
        backlinks.append("- 提及概念：")
        for m in matched:
            backlinks.append(f"  - {m}")

    section = "\n\n---\n\n## 关联\n\n" + "\n".join(backlinks) + "\n"
    filepath.write_text(content.rstrip("\n") + section, encoding="utf-8")

    was_updated = not (has_source and has_summary)
    return (was_updated, len(matched))


def main():
    vault_path = "/Users/mac/Documents/Obsidian Vault"
    transcripts_dir = Path(vault_path) / "raw" / "transcripts" / "钟老师"

    if not transcripts_dir.exists():
        print(f"Directory not found: {transcripts_dir}")
        sys.exit(1)

    wikilinks, signatures = _load_known_concepts(vault_path)

    total_terms = sum(len(s) for s in signatures.values())
    avg_terms = total_terms / max(len(signatures), 1)
    print(f"Loaded {len(wikilinks)} concepts, {total_terms} IDF-filtered signature terms ({avg_terms:.0f} avg/concept)")

    md_files = sorted(transcripts_dir.glob("*.md"))
    md_files = [f for f in md_files if not f.name.startswith("_")]
    print(f"Found {len(md_files)} transcript notes\n")

    updated = 0
    already_complete = 0
    concept_hits: dict[int, int] = {}

    for i, fp in enumerate(md_files):
        modified, n_concepts = backfill_note(fp, wikilinks, signatures)
        concept_hits[n_concepts] = concept_hits.get(n_concepts, 0) + 1
        if modified:
            updated += 1
        else:
            already_complete += 1
        if (i + 1) % 20 == 0 or i < 5 or i >= len(md_files) - 3:
            status = "🔄" if modified else "✅"
            print(f"  [{i+1}/{len(md_files)}] {status} {fp.name} ({n_concepts} concepts)")

    print(f"\n{'='*50}")
    print(f"Updated: {updated} | Already complete: {already_complete}")
    print(f"Concept distribution: {dict(sorted(concept_hits.items()))}")


if __name__ == "__main__":
    main()

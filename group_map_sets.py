#!/usr/bin/env python3
"""
Detect and assign logical map sets (`map_set` + `variant_label`) across amber_map_index.json.

Handles:
1. CamelCase / underscore creator sets (e.g., Czepeku):
   - PortPirateTavern_OriginalTavernLevel_Day_Gridless.jpg
   - GL_ZahuatilRuins04_Desert_Day_22x34.jpg
2. Hyphenated multi-level / variant sets (e.g., Milby's Maps):
   - Deepspire-1F-Unfurnished-VTT-140px-49x44.jpg
   - Ard-Skellig-2F-Gridless-VTT-140px-57x95.jpg
   - Black-Ziggurat-Astral-StatuesOnly-Gridless-VTT-140px-50x113.jpg
3. Shadow Vault snake_case floor / level / copy sets:
   - gothic_manor_ground_floor.jpg / gothic_manor_upper_floor.jpg
   - 10_lvl0_49x72_100ppi_gridless_day.jpg .. 10_lvl5_...
   - scholars_cluttered_study.jpg / scholars_cluttered_study_2.jpg

Only assigns `map_set` when >= 2 records in the SAME compendium share a detected set.
Defaults to --dry-run. Use --apply to create a backup and write amber_map_index.json atomically.
"""

import argparse
import json
import re
import shutil
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

INDEX_PATH = Path("amber_map_index.json")
BACKUPS_DIR = Path("backups")

# Technical tokens stripped from filenames (not part of set name or variant label)
TECH_NOISE_EXACT = {
    "vtt",
    "gridless",
    "gridded",
    "grid",
    "nogrid",
    "hires",
    "hireslarge",
    "roll20",
    "foundry",
    "unfurnished",
    "furnished",
    "prelim",
}

TECH_NOISE_PATTERNS = [
    re.compile(r"^\d+x\d+(?:px)?$", re.IGNORECASE),
    re.compile(r"^\d+px$", re.IGNORECASE),
    re.compile(r"^\d+ppi$", re.IGNORECASE),
]

# Lighting / weather / season tokens formatted in parentheses when trailing a multi-part CamelCase variant
PARENS_SUFFIX_TOKENS = {
    "day",
    "night",
    "sunset",
    "sunrise",
    "dawn",
    "dusk",
    "rain",
    "snow",
    "mist",
    "fog",
    "storm",
    "winter",
    "autumn",
    "fall",
    "summer",
    "spring",
    "lit",
    "unlit",
    "dark",
    "bloodmoon",
    "shadowfell",
    "feywild",
    "astral",
    "haunted",
    "ruined",
    "burning",
    "flooded",
    "frozen",
}

# Hyphenated variant/floor/modifier token patterns (Milby & similar)
HYPHEN_VARIANT_PATTERNS = [
    re.compile(r"^(?:\d+F|B\d+)+$", re.IGNORECASE),
    re.compile(r"^\d+Fand[A-Za-z]+$", re.IGNORECASE),
    re.compile(
        r"^(?:lower|upper|ground|top|main|first|second|third)(?:levels?|floors?|decks?)?$",
        re.IGNORECASE,
    ),
    re.compile(r"^vault\d+$", re.IGNORECASE),
    re.compile(r"^no[a-z]{3,}$", re.IGNORECASE),  # NoAirPockets, NoGunpowder, NoBuildings, etc.
    re.compile(r"^[a-z]{3,}only$", re.IGNORECASE),  # StatuesOnly, HandOnly
    re.compile(r"^\d+$"),
]

HYPHEN_VARIANT_EXACT = {
    "basement",
    "cellar",
    "attic",
    "roof",
    "roofs",
    "rooftop",
    "rooftops",
    "interior",
    "exterior",
    "underground",
    "underworks",
    "underdark",
    "underdarkentrance",
    "entrance",
    "grotto",
    "cave",
    "complete",
    "combined",
    "clean",
    "alternate",
    "alt",
    "altunfurnished",
    "modular",
    "annotated",
    "large",
    "small",
    "medium",
    "day",
    "night",
    "dark",
    "dry",
    "ruined",
    "unburnt",
    "sealed",
    "land",
    "surface",
    "hightide",
    "lowtide",
    "astral",
    "moving",
    "spelljammer",
    "submarine",
    "torpedoes",
    "crawlspaces",
    "bridgeclosed",
    "emptypit",
    "lightingversion",
    "unarmed",
    "nocrest",
}

# Explicit trailing variant/floor patterns for lowercase snake_case filenames (Shadow Vault)
SNAKE_VARIANT_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"_(ground_floor)$", re.IGNORECASE), "Ground Floor"),
    (re.compile(r"_(first_floor|1st[_-]floor)$", re.IGNORECASE), "1st Floor"),
    (re.compile(r"_(second_floor|2nd[_-]floor)$", re.IGNORECASE), "2nd Floor"),
    (re.compile(r"_(third_floor|3rd[_-]floor)$", re.IGNORECASE), "3rd Floor"),
    (re.compile(r"_(upper_floor)$", re.IGNORECASE), "Upper Floor"),
    (re.compile(r"_(lower_floor)$", re.IGNORECASE), "Lower Floor"),
    (re.compile(r"_(top_floor)$", re.IGNORECASE), "Top Floor"),
    (re.compile(r"_(main_floor)$", re.IGNORECASE), "Main Floor"),
    (re.compile(r"_(basement)$", re.IGNORECASE), "Basement"),
    (re.compile(r"_(cellar)$", re.IGNORECASE), "Cellar"),
    (re.compile(r"_(attic)$", re.IGNORECASE), "Attic"),
    (re.compile(r"_(roof|rooftop|rooftops)$", re.IGNORECASE), "Roof"),
    (re.compile(r"_(interior)$", re.IGNORECASE), "Interior"),
    (re.compile(r"_(exterior)$", re.IGNORECASE), "Exterior"),
    (re.compile(r"_(at_night|night)$", re.IGNORECASE), "Night"),
    (re.compile(r"_(day)$", re.IGNORECASE), "Day"),
]

FLOOR_CODE_RE = re.compile(r"^(?:\d+F|B\d+)+$", re.IGNORECASE)
MINOR_TITLE_WORDS = {"a", "an", "and", "at", "by", "de", "for", "in", "of", "on", "or", "the", "to"}


@dataclass
class ParsedFilename:
    style: str  # "camel", "hyphen", "snake"
    base_key: str
    set_name: str
    variant_label: str
    dim_tag: str
    ext: str
    tokens: List[str]
    has_explicit_variant: bool


def is_tech_noise(token: str) -> bool:
    low = token.lower()
    if low in TECH_NOISE_EXACT:
        return True
    return any(pat.match(token) for pat in TECH_NOISE_PATTERNS)


def extract_dim_tag(tokens: List[str]) -> str:
    dims = [t for t in tokens if re.match(r"^\d+x\d+(?:px)?$", t, re.IGNORECASE)]
    if dims:
        return dims[-1]
    px = [t for t in tokens if re.match(r"^\d+px$", t, re.IGNORECASE)]
    if px:
        return px[-1]
    return ""


def split_camel_case(token: str) -> str:
    if not token:
        return ""
    if FLOOR_CODE_RE.match(token):
        return token.upper()
    if token.isupper() and len(token) > 2:
        # e.g. DARK -> Dark, DRY -> Dry (preserve short acronyms like 1F, B1, GL)
        return token.title()
    s = re.sub(r"(\d+F)(and)([A-Z])", r"\1 \2 \3", token)
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    if not re.match(r"^[Bb]\d+$", s):
        s = re.sub(r"([A-Za-z])(\d+)$", r"\1 \2", s)
    return re.sub(r"\s+", " ", s).strip()


def smart_title(text: str) -> str:
    words = text.split()
    out = []
    for i, w in enumerate(words):
        if FLOOR_CODE_RE.match(w):
            out.append(w.upper())
        elif i > 0 and w.lower() in MINOR_TITLE_WORDS:
            out.append(w.lower())
        elif any(c.isupper() for c in w[1:]):
            # Already mixed case
            out.append(w)
        else:
            out.append(w[:1].upper() + w[1:].lower() if w else w)
    return " ".join(out)


def normalize_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def is_hyphen_variant_token(token: str) -> bool:
    low = token.lower()
    if low in HYPHEN_VARIANT_EXACT:
        return True
    return any(pat.match(token) for pat in HYPHEN_VARIANT_PATTERNS)


def format_camel_variant(num_suffix: str, variant_parts: List[str]) -> str:
    human_parts = [split_camel_case(p) for p in variant_parts if p]
    if num_suffix:
        if human_parts:
            return f"{num_suffix} - {' '.join(human_parts)}"
        return num_suffix
    if not human_parts:
        return ""
    if len(human_parts) >= 2 and variant_parts[-1].lower() in PARENS_SUFFIX_TOKENS:
        lead = " - ".join(human_parts[:-1])
        return f"{lead} ({human_parts[-1]})"
    return " - ".join(human_parts)


def format_hyphen_variant(variant_tokens: List[str]) -> str:
    if not variant_tokens:
        return ""
    parts = []
    for tok in variant_tokens:
        if tok.lower() == "altunfurnished":
            parts.append("Alternate")
        else:
            parts.append(split_camel_case(tok))
    return " ".join(parts).strip()


def parse_camel_underscore(stem: str, ext: str) -> ParsedFilename:
    cleaned_stem = re.sub(r"^(?:GL|Gridless|Gridded|Grid)_+", "", stem, flags=re.IGNORECASE)
    raw_parts = [p for p in cleaned_stem.split("_") if p]
    dim_tag = extract_dim_tag(raw_parts)

    # Strip technical noise tokens from trailing/interior positions (never drop the first segment)
    kept: List[str] = []
    for idx, part in enumerate(raw_parts):
        if idx > 0 and is_tech_noise(part):
            continue
        kept.append(part)

    if not kept:
        kept = [cleaned_stem or stem]

    raw_base = kept[0]
    rest = kept[1:]

    # Strip trailing numeric suffix from base stem (e.g., ZahuatilRuins04 -> ZahuatilRuins + "04")
    num_suffix = ""
    m_num = re.match(r"^([A-Za-z][A-Za-z0-9-]*?[A-Za-z])(\d+)$", raw_base)
    if m_num:
        raw_base = m_num.group(1)
        num_suffix = m_num.group(2)

    # Split hyphenated subparts inside raw_base if any, then split CamelCase
    base_words = " ".join(split_camel_case(seg) for seg in raw_base.split("-") if seg)
    set_name = smart_title(base_words) if base_words else raw_base
    variant_label = format_camel_variant(num_suffix, rest)

    return ParsedFilename(
        style="camel",
        base_key=normalize_key(set_name),
        set_name=set_name,
        variant_label=variant_label,
        dim_tag=dim_tag,
        ext=ext,
        tokens=[raw_base] + rest,
        has_explicit_variant=bool(num_suffix or rest),
    )


def parse_hyphenated(stem: str, ext: str) -> ParsedFilename:
    raw_tokens = [t for t in stem.split("-") if t]
    dim_tag = extract_dim_tag(raw_tokens)

    # Keep meaningful tokens (strip VTT, Gridless, Unfurnished, 140px, 45x62, etc.)
    clean_tokens: List[str] = []
    for idx, tok in enumerate(raw_tokens):
        if idx > 0 and is_tech_noise(tok):
            continue
        clean_tokens.append(tok)

    if not clean_tokens:
        clean_tokens = raw_tokens or [stem]

    # Find earliest variant/floor/modifier token after index 0
    split_idx = len(clean_tokens)
    for i in range(1, len(clean_tokens)):
        if is_hyphen_variant_token(clean_tokens[i]):
            split_idx = i
            break

    base_tokens = clean_tokens[:split_idx]
    variant_tokens = clean_tokens[split_idx:]

    # Check trailing digit attached to the final base token (e.g., Tunnels1, Tower2, Coast1)
    if base_tokens:
        m_tail = re.match(r"^([A-Za-z][A-Za-z]*?)(\d+)$", base_tokens[-1])
        if m_tail and not FLOOR_CODE_RE.match(base_tokens[-1]):
            base_tokens = base_tokens[:-1] + [m_tail.group(1)]
            variant_tokens = [m_tail.group(2)] + variant_tokens

    base_human = " ".join(split_camel_case(t) for t in base_tokens)
    set_name = smart_title(base_human)
    variant_label = format_hyphen_variant(variant_tokens)

    return ParsedFilename(
        style="hyphen",
        base_key=normalize_key(set_name),
        set_name=set_name,
        variant_label=variant_label,
        dim_tag=dim_tag,
        ext=ext,
        tokens=clean_tokens,
        has_explicit_variant=bool(variant_tokens),
    )


def parse_snake_case(stem: str, ext: str) -> ParsedFilename:
    parts = [p for p in stem.split("_") if p]
    dim_tag = extract_dim_tag(parts)

    # Pattern 3a: Numbered multi-level packs like 10_lvl0_49x72_100ppi_gridless_day
    m_lvl = re.match(r"^(\d+)_lvl(\d+)(?:_|$)", stem, re.IGNORECASE)
    if m_lvl:
        pack_num = m_lvl.group(1)
        lvl_num = m_lvl.group(2)
        set_name = f"Map {pack_num}"
        return ParsedFilename(
            style="snake",
            base_key=normalize_key(set_name),
            set_name=set_name,
            variant_label=f"Level {lvl_num}",
            dim_tag=dim_tag,
            ext=ext,
            tokens=parts,
            has_explicit_variant=True,
        )

    # Pattern 3b: Numbered pack files like 7_1_industrial-harbour_50x40_100ppi_gridless_day
    # or floor pairs like 2_1_roof_30x30... / 6_2_1st-floor_34x44...
    m_num_pair = re.match(r"^(\d+)_(\d+)(?:_(.*))?$", stem)
    if m_num_pair:
        major, minor, tail = m_num_pair.group(1), m_num_pair.group(2), m_num_pair.group(3) or ""
        tail_tokens = [t for t in tail.split("_") if t and not is_tech_noise(t) and t.lower() not in {"day", "night"}]
        if not tail_tokens:
            set_name = f"Map {major}-{minor}"
            return ParsedFilename(
                style="snake",
                base_key=normalize_key(set_name),
                set_name=set_name,
                variant_label="",
                dim_tag=dim_tag,
                ext=ext,
                tokens=parts,
                has_explicit_variant=False,
            )
        if len(tail_tokens) == 1 and re.match(r"^(?:roof|1st-floor|2nd-floor|3rd-floor|basement|ground-floor|upper-floor)$", tail_tokens[0], re.IGNORECASE):
            set_name = f"Map {major}-{minor}"
            vlabel = smart_title(tail_tokens[0].replace("-", " "))
            return ParsedFilename(
                style="snake",
                base_key=normalize_key(set_name),
                set_name=set_name,
                variant_label=vlabel,
                dim_tag=dim_tag,
                ext=ext,
                tokens=parts,
                has_explicit_variant=True,
            )
        # Shared named sub-pack like 7_1_industrial-harbour..7_4_industrial-harbour
        topic = smart_title(" ".join(t.replace("-", " ") for t in tail_tokens))
        return ParsedFilename(
            style="snake",
            base_key=normalize_key(f"{major} {topic}"),
            set_name=topic,
            variant_label=f"Part {minor}",
            dim_tag=dim_tag,
            ext=ext,
            tokens=parts,
            has_explicit_variant=True,
        )

    # Pattern 3c: Named snake_case maps with explicit floor/variant/number suffixes
    # First strip trailing technical tokens
    kept_parts = list(parts)
    while len(kept_parts) > 1 and is_tech_noise(kept_parts[-1]):
        kept_parts.pop()
    working = "_".join(kept_parts)

    variant_labels: List[str] = []
    # Strip trailing copy number like _2, _3 (only when base has >= 2 words)
    m_copy = re.match(r"^(.+)_(\d+)$", working)
    if m_copy and "_" in m_copy.group(1):
        working = m_copy.group(1)
        variant_labels.insert(0, f"Variant {m_copy.group(2)}")

    # Strip explicit floor/lighting suffixes (only when remaining base has >= 2 words)
    for pat, label in SNAKE_VARIANT_PATTERNS:
        m = pat.search(working)
        if m:
            candidate_base = working[: m.start()]
            if "_" in candidate_base:
                working = candidate_base
                variant_labels.insert(0, label)
                break

    set_name = smart_title(working.replace("_", " ").replace("-", " "))
    variant_label = " - ".join(variant_labels)

    return ParsedFilename(
        style="snake",
        base_key=normalize_key(set_name),
        set_name=set_name,
        variant_label=variant_label,
        dim_tag=dim_tag,
        ext=ext,
        tokens=kept_parts,
        has_explicit_variant=bool(variant_labels),
    )


def parse_filename(filename: str) -> ParsedFilename:
    p = Path(filename)
    stem = p.stem
    ext = p.suffix.lstrip(".").upper()

    has_underscore = "_" in stem
    has_hyphen = "-" in stem
    starts_gl_prefix = bool(re.match(r"^(?:GL|Gridless|Gridded|Grid)_+", stem, re.IGNORECASE))
    # CamelCase check: at least one underscore segment has both upper and lower letters with internal uppercase
    underscore_parts = [seg for seg in stem.split("_") if seg]
    has_camel_segment = any(
        re.search(r"[a-z][A-Z]", seg) or (seg[:1].isupper() and any(c.islower() for c in seg))
        for seg in underscore_parts
    )

    if starts_gl_prefix or (has_underscore and has_camel_segment):
        return parse_camel_underscore(stem, ext)
    if has_hyphen and not has_underscore:
        return parse_hyphenated(stem, ext)
    return parse_snake_case(stem, ext)


def detect_map_sets(records: List[dict]) -> Dict[int, Tuple[str, str]]:
    """
    Detect logical map sets across records, strictly scoped within each compendium.
    Returns {record_index: (map_set, variant_label)} for every record belonging to a
    set of >= 2 records in the same compendium.
    """
    by_comp: Dict[str, List[Tuple[int, dict, ParsedFilename]]] = defaultdict(list)
    for idx, rec in enumerate(records):
        comp = (rec.get("compendium") or "Shadow Vault").strip()
        fn = rec.get("filename") or ""
        if not fn:
            continue
        by_comp[comp].append((idx, rec, parse_filename(fn)))

    assignments: Dict[int, Tuple[str, str]] = {}

    for comp, items in by_comp.items():
        # First pass: group by initial base_key
        initial_groups: Dict[str, List[Tuple[int, dict, ParsedFilename]]] = defaultdict(list)
        for item in items:
            if item[2].base_key:
                initial_groups[item[2].base_key].append(item)

        # Second pass (hyphenated only): attach exact-base prefix siblings
        # e.g., Deepspire-Harbor-Tower -> Deepspire; Cobalt-Flotilla-Naval-Battle -> Cobalt-Flotilla;
        # Stygian-City-Aboleth-Lair -> Stygian-City; Circensis-Underworks -> Circensis.
        # Only bases that EITHER exist as an exact standalone base OR already have >= 2 members qualify.
        established_hyphen_bases: Dict[Tuple[str, ...], Tuple[str, str]] = {}
        for base_key, members in initial_groups.items():
            hyphen_members = [m for m in members if m[2].style == "hyphen"]
            if not hyphen_members:
                continue
            has_exact_base = any(not m[2].has_explicit_variant for m in hyphen_members)
            if has_exact_base or len(hyphen_members) >= 2:
                # Reconstruct normalized base token tuple from set_name words
                rep = hyphen_members[0][2]
                base_tok_tuple = tuple(rep.base_key.split())
                if base_tok_tuple:
                    established_hyphen_bases[base_tok_tuple] = (base_key, rep.set_name)

        # Sort established bases longest-first so "Vayls Firth Palace" wins over any shorter prefix
        sorted_bases = sorted(established_hyphen_bases.keys(), key=len, reverse=True)

        final_groups: Dict[str, List[Tuple[int, dict, ParsedFilename]]] = defaultdict(list)
        for idx, rec, parsed in items:
            assigned_key = parsed.base_key
            assigned_parsed = parsed

            if parsed.style == "hyphen" and len(initial_groups[parsed.base_key]) < 2:
                # Try matching against established bases using cleaned token words
                clean_words = []
                for tok in parsed.tokens:
                    clean_words.extend(normalize_key(split_camel_case(tok)).split())
                for base_tuple in sorted_bases:
                    if len(clean_words) > len(base_tuple) and tuple(clean_words[: len(base_tuple)]) == base_tuple:
                        target_key, target_set_name = established_hyphen_bases[base_tuple]
                        if target_key != parsed.base_key:
                            # Rebuild variant_label from the remaining suffix words/tokens
                            # Find how many raw cleaned tokens cover len(base_tuple) normalized words
                            word_count = 0
                            cut = 0
                            for ti, tok in enumerate(parsed.tokens):
                                w = normalize_key(split_camel_case(tok)).split()
                                word_count += len(w)
                                cut = ti + 1
                                if word_count >= len(base_tuple):
                                    break
                            suffix_tokens = parsed.tokens[cut:]
                            new_vlabel = format_hyphen_variant(suffix_tokens)
                            assigned_key = target_key
                            assigned_parsed = ParsedFilename(
                                style=parsed.style,
                                base_key=target_key,
                                set_name=target_set_name,
                                variant_label=new_vlabel,
                                dim_tag=parsed.dim_tag,
                                ext=parsed.ext,
                                tokens=parsed.tokens,
                                has_explicit_variant=True,
                            )
                            break

            if assigned_key:
                final_groups[assigned_key].append((idx, rec, assigned_parsed))

        # Keep only sets with >= 2 records in this compendium
        for base_key, members in final_groups.items():
            if len(members) < 2:
                continue

            # Pick canonical display name (prefer shortest/most common capitalization)
            set_name = members[0][2].set_name

            # Fill empty variant labels as "Original"
            raw_labels = [m[2].variant_label or "Original" for m in members]

            # Disambiguate any duplicate variant labels within the same set
            label_counts: Dict[str, int] = defaultdict(int)
            for lbl in raw_labels:
                label_counts[lbl] += 1

            resolved_labels: List[str] = []
            seen_final: Dict[str, int] = defaultdict(int)
            for (idx, rec, parsed), lbl in zip(members, raw_labels):
                final_lbl = lbl
                if label_counts[lbl] > 1:
                    fn_low = (rec.get("filename") or "").lower()
                    if "unfurnished" in fn_low and any("unfurnished" not in (m[1].get("filename") or "").lower() for m in members):
                        final_lbl = f"{lbl} (Unfurnished)" if lbl != "Original" else "Unfurnished"
                    elif parsed.dim_tag:
                        final_lbl = f"{lbl} ({parsed.dim_tag})" if lbl != "Original" else parsed.dim_tag
                    else:
                        final_lbl = f"{lbl} ({parsed.ext})"
                seen_final[final_lbl] += 1
                if seen_final[final_lbl] > 1:
                    final_lbl = f"{final_lbl} #{seen_final[final_lbl]}"
                resolved_labels.append(final_lbl)

            for (idx, rec, parsed), final_lbl in zip(members, resolved_labels):
                assignments[idx] = (set_name, final_lbl)

    return assignments


def apply_map_sets_to_records(
    records: List[dict],
    *,
    force: bool = False,
    target_compendium: Optional[str] = None,
) -> dict:
    """
    Apply detected map_set & variant_label to records in place.
    - Never overwrites an existing map_set on curated=True records unless force=True.
    - Clears stale auto-detected map_set on uncurated records only if force=True.
    Returns summary stats dict.
    """
    detected = detect_map_sets(records)

    updated = 0
    preserved_curated = 0
    unchanged = 0
    assigned_sets = defaultdict(list)

    for idx, rec in enumerate(records):
        comp = (rec.get("compendium") or "Shadow Vault").strip()
        if target_compendium is not None and comp != target_compendium:
            continue

        proposal = detected.get(idx)
        existing_set = rec.get("map_set")
        existing_label = rec.get("variant_label")
        is_curated = rec.get("curated") is True

        if proposal is None:
            if force and existing_set:
                rec.pop("map_set", None)
                rec.pop("variant_label", None)
                updated += 1
            else:
                unchanged += 1
            continue

        new_set, new_label = proposal
        if existing_set and is_curated and not force:
            preserved_curated += 1
            assigned_sets[(comp, existing_set)].append((rec["filename"], existing_label or new_label))
            continue

        if existing_set == new_set and existing_label == new_label:
            unchanged += 1
        else:
            rec["map_set"] = new_set
            rec["variant_label"] = new_label
            updated += 1
        assigned_sets[(comp, new_set)].append((rec["filename"], new_label))

    return {
        "updated": updated,
        "preserved_curated": preserved_curated,
        "unchanged": unchanged,
        "sets": assigned_sets,
        "total_grouped_records": sum(len(v) for v in assigned_sets.values()),
    }


def save_index_atomic(records: list, index_path: Path = INDEX_PATH):
    sorted_records = sorted(records, key=lambda r: (r.get("compendium", ""), r.get("filename", "")))
    tmp_path = index_path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(sorted_records, f, indent=2)
    tmp_path.replace(index_path)


def backup_index(index_path: Path = INDEX_PATH) -> Path:
    BACKUPS_DIR.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = BACKUPS_DIR / f"amber_map_index_pre_group_sets_{ts}.json"
    shutil.copy2(index_path, backup_path)
    return backup_path


def main():
    parser = argparse.ArgumentParser(
        description="Auto-detect logical map sets (map_set + variant_label) in amber_map_index.json."
    )
    parser.add_argument(
        "--index",
        default=str(INDEX_PATH),
        help="Path to amber_map_index.json (default: amber_map_index.json)",
    )
    parser.add_argument(
        "--compendium",
        default=None,
        help="Limit grouping preview/apply to a single compendium",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview all proposed map sets without modifying any files (default mode)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Back up amber_map_index.json and write detected map_set/variant_label values atomically",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing map_set values even on curated=true records",
    )
    args = parser.parse_args()

    if args.dry_run and args.apply:
        print("Error: --dry-run and --apply are mutually exclusive.")
        sys.exit(1)

    index_path = Path(args.index)
    if not index_path.exists():
        print(f"Error: {index_path} not found.")
        sys.exit(1)

    with open(index_path, "r", encoding="utf-8") as f:
        records = json.load(f)

    # Run detection on a copy for dry-run so nothing is mutated unless --apply
    working = [dict(r) for r in records]
    stats = apply_map_sets_to_records(working, force=args.force, target_compendium=args.compendium)
    sets = stats["sets"]

    mode_label = "APPLY" if args.apply else "DRY RUN (No files modified)"
    print(f"=== MAP SET AUTO-GROUPER — {mode_label} ===")
    print(f"Total records in index : {len(records)}")
    print(f"Detected map sets      : {len(sets)}")
    print(f"Maps inside sets       : {stats['total_grouped_records']}")
    print(f"Standalone maps        : {len(records) - stats['total_grouped_records']}")
    print(f"Records to update      : {stats['updated']}")
    if stats["preserved_curated"]:
        print(f"Preserved curated sets : {stats['preserved_curated']}")
    print()

    for (comp, set_name) in sorted(sets.keys(), key=lambda k: (k[0], k[1])):
        members = sorted(sets[(comp, set_name)], key=lambda x: (x[1], x[0]))
        print(f"[{comp}] {set_name} ({len(members)} maps)")
        for fn, vlabel in members:
            print(f"    - {vlabel:32s} | {fn}")

    if not args.apply:
        print("\nDry run complete. Re-run with --apply to save these map sets to amber_map_index.json.")
        return

    backup_path = backup_index(index_path)
    save_index_atomic(working, index_path)
    print(f"\nBackup saved to : {backup_path}")
    print(f"Updated index   : {index_path} ({stats['updated']} records updated)")


if __name__ == "__main__":
    main()

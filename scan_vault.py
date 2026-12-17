import sys
import re
import json
from pathlib import Path
from PIL import Image

# Prevent decompression bomb warnings on large battlemaps
Image.MAX_IMAGE_PIXELS = None

VALID_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
INDEX_PATH = Path("amber_map_index.json")
THUMB_DIR = Path("thumbnails")
FOUNDRY_DATA_DIR = Path("~/Library/Application Support/FoundryVTT/Data").expanduser().resolve()
OWNED_MODULES = {
    "shadow-vault": ("Shadow Vault", "shadow-vault__"),
    "czepeku-vault": ("Czepeku", "czepeku__"),
}


def extract_grid_size(filename: str, width: int) -> int:
    """Calculate grid size if dimensions like 25x25 exist in the filename."""
    match = re.search(r"(\d+)x(\d+)", filename, re.IGNORECASE)
    if match:
        cols = int(match.group(1))
        if cols > 0:
            return round(width / cols)
    return 100


def make_default_title(filename: str) -> str:
    """Turn 'whiskey_point_pirate_fort.jpg' into 'Whiskey Point Pirate Fort'."""
    stem = Path(filename).stem
    cleaned = re.sub(r"[_\-]+", " ", stem)
    return cleaned.strip().title()


def load_index() -> list:
    if INDEX_PATH.exists():
        with open(INDEX_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def is_owned_rel_path(rel_path: str) -> bool:
    return any(rel_path.startswith(f"modules/{mod}/") for mod in OWNED_MODULES)


def ensure_schema(record: dict) -> dict:
    """Guarantee every record has the multi-compendium v2.1 fields."""
    record.setdefault("compendium", "Shadow Vault")
    record.setdefault("managed_by_vault", is_owned_rel_path(record.get("relative_path", "")))
    record.setdefault("curated", False)
    record.setdefault("eras", [])
    record.setdefault("environments", [])
    record.setdefault("structures", [])
    record.setdefault("features", [])
    record.setdefault("shadow_shift_cues", [])
    record.setdefault("summary", "")
    record.setdefault("grid_size", 100)
    return record


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 scan_vault.py <path_to_owned_vault_images_folder>")
        sys.exit(1)

    source_dir = Path(sys.argv[1]).expanduser().resolve()
    if not source_dir.is_dir():
        print(f"Error: {source_dir} is not a valid directory.")
        sys.exit(1)

    # Guardrail: scan_vault.py rotates portrait maps in place and must NEVER run on third-party modules
    matched_mod = next((mod for mod in OWNED_MODULES if mod in source_dir.parts), None)
    if not matched_mod:
        allowed = ", ".join(sorted(OWNED_MODULES))
        print(f"Error: scan_vault.py is restricted to owned vault directories ({allowed}); refusing to modify {source_dir}.")
        sys.exit(1)

    default_compendium, default_thumb_prefix = OWNED_MODULES[matched_mod]
    try:
        rel_prefix = source_dir.relative_to(FOUNDRY_DATA_DIR).as_posix()
    except ValueError:
        rel_prefix = f"modules/{matched_mod}/images"

    THUMB_DIR.mkdir(exist_ok=True)

    existing_records = [ensure_schema(r) for r in load_index()]
    scoped_by_filename = {}
    other_records = []
    prefix_slash = f"{rel_prefix}/"
    for r in existing_records:
        if r.get("managed_by_vault", True) and r.get("relative_path", "").startswith(prefix_slash):
            scoped_by_filename[r["filename"]] = r
        else:
            other_records.append(r)

    disk_files = sorted(
        p for p in source_dir.iterdir()
        if p.is_file() and p.suffix.lower() in VALID_EXTS and not p.name.startswith(".")
    )
    disk_filenames = {p.name for p in disk_files}
    stem_counts = {}
    for p in disk_files:
        stem_counts[p.stem] = stem_counts.get(p.stem, 0) + 1

    added = 0
    thumbs_built = 0
    rotated = 0

    print(f"Scanning {len(disk_files)} images in {source_dir} ({default_compendium})...")

    for img_path in disk_files:
        filename = img_path.name
        is_new = filename not in scoped_by_filename
        existing_thumb = None if is_new else scoped_by_filename[filename].get("thumb_filename")
        if existing_thumb:
            thumb_filename = existing_thumb
        elif stem_counts[img_path.stem] > 1:
            thumb_filename = f"{default_thumb_prefix}{img_path.stem}_{img_path.suffix.lstrip('.').lower()}.jpg"
        else:
            thumb_filename = f"{default_thumb_prefix}{img_path.stem}.jpg"
        thumb_path = THUMB_DIR / thumb_filename

        needs_thumb = not thumb_path.exists()

        # Only open the full-res image if it's new or missing its thumbnail
        if is_new or needs_thumb:
            try:
                with Image.open(img_path) as img:
                    width, height = img.size

                    # Standardize portrait maps to landscape
                    if height > width:
                        img = img.transpose(Image.Transpose.ROTATE_90)
                        img.save(img_path)
                        width, height = img.size
                        rotated += 1

                    # Generate local 500px JPEG thumbnail
                    if needs_thumb:
                        thumb_img = img.copy()
                        thumb_img.thumbnail((500, 500))
                        if thumb_img.mode in ("RGBA", "P"):
                            thumb_img = thumb_img.convert("RGB")
                        thumb_img.save(thumb_path, format="JPEG", quality=80)
                        thumbs_built += 1

                if is_new:
                    scoped_by_filename[filename] = {
                        "filename": filename,
                        "thumb_filename": thumb_filename,
                        "relative_path": f"{rel_prefix}/{filename}",
                        "compendium": default_compendium,
                        "managed_by_vault": True,
                        "title": make_default_title(filename),
                        "width": width,
                        "height": height,
                        "grid_size": extract_grid_size(filename, width),
                        "eras": [],
                        "environments": [],
                        "structures": [],
                        "summary": "",
                        "features": [],
                        "shadow_shift_cues": [],
                        "curated": False,
                    }
                    added += 1
                else:
                    scoped_by_filename[filename]["thumb_filename"] = thumb_filename
                    scoped_by_filename[filename]["width"] = width
                    scoped_by_filename[filename]["height"] = height

            except Exception as e:
                print(f"[!] Failed to process {filename}: {e}")

    # Audit for orphaned entries in this vault whose files are no longer on disk
    orphans = [name for name in scoped_by_filename if name not in disk_filenames]

    # Combine scoped vault + untouched other/read-only records and save atomically
    final_records = sorted(
        list(scoped_by_filename.values()) + other_records,
        key=lambda r: (r.get("compendium", ""), r.get("filename", "")),
    )
    tmp_path = INDEX_PATH.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(final_records, f, indent=2)
    tmp_path.replace(INDEX_PATH)

    print("\n--- Scan Complete ---")
    print(f"Total maps in index : {len(final_records)} (this vault: {len(scoped_by_filename)}, other/read-only: {len(other_records)})")
    print(f"New maps added      : {added}")
    print(f"Thumbnails built    : {thumbs_built}")
    print(f"Portrait rotated    : {rotated}")
    if orphans:
        print(f"[!] Orphaned entries in {rel_prefix} (in JSON, missing on disk): {len(orphans)}")
        for o in orphans[:10]:
            print(f"    - {o}")
        if len(orphans) > 10:
            print(f"    ... and {len(orphans) - 10} more")


if __name__ == "__main__":
    main()

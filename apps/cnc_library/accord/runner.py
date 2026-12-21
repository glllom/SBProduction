from __future__ import annotations

import argparse
import shutil
from pathlib import Path
from typing import Iterable, Iterator, Optional

from .catalog import DOOR_FAMILIES
from .converter import WinxisoConverter
from .recipes import RECIPES
from .schema import DoorFamilySpec, GeneratedProgram, RecipeContext

BASE_DIR = Path(__file__).resolve().parent


def iter_programs(
        families: Iterable[DoorFamilySpec] = DOOR_FAMILIES,
) -> Iterator[GeneratedProgram]:
    """Yields relative output path and .xxl text without touching the disk."""
    for family in families:
        recipe_fn = RECIPES[family.recipe]
        for lock in family.locks:
            for hinge in family.hinges:
                for eng in family.engravings:
                    for direction in family.directions:
                        ctx = RecipeContext(
                            family=family,
                            lock=lock,
                            hinge=hinge,
                            engraving=eng,
                            direction=direction,
                        )
                        rel_dir = Path(family.code) / lock.code / hinge.code / eng.code
                        filename = f"{family.code}_{lock.code}_{hinge.code}_{eng.code}_{direction}.xxl"
                        yield GeneratedProgram(
                            rel_path=rel_dir / filename,
                            xxl_code=recipe_fn(ctx),
                        )


def _clear_directory(root: Path) -> None:
    """Removes all files, symlinks, and subdirectories inside root."""
    if not root.exists():
        root.mkdir(parents=True, exist_ok=True)
        return

    for item in root.iterdir():
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()


def build_library(
        output_dir: str | Path,
        families: Iterable[DoorFamilySpec] = DOOR_FAMILIES,
        converter: Optional[WinxisoConverter] = None,
        keep_xxl: bool = True,
        clean: bool = True,
) -> int:
    root = Path(output_dir).resolve()
    if clean:
        _clear_directory(root)
    else:
        root.mkdir(parents=True, exist_ok=True)

    count = 0
    for prog in iter_programs(families):
        xxl_path = root / prog.rel_path
        xxl_path.parent.mkdir(parents=True, exist_ok=True)
        # Xilog expects Windows line endings (CRLF) and ANSI/cp1255 encoding
        xxl_path.write_bytes(prog.xxl_code.replace("\n", "\r\n").encode("cp1255"))

        if converter is not None:
            converter.convert_file(xxl_path, keep_xxl=keep_xxl)

        count += 1

    return count


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Accord CNC programs.")
    parser.add_argument(
        "-c",
        "--convert",
        action="store_true",
        help="Run Winxiso converter to produce .pgm files instead of keeping .xxl files.",
    )
    args = parser.parse_args()

    output_dir = BASE_DIR / "BC"
    winxiso_exe = BASE_DIR / "Bin/Winxiso.exe"
    preview_bmp = BASE_DIR / "preview_accord.bmp"

    conv = WinxisoConverter(winxiso_exe, preview_bmp) if args.convert else None
    total = build_library(
        output_dir=output_dir,
        converter=conv,
        keep_xxl=not args.convert,
        clean=True,
    )
    mode = "PGM (with converter)" if args.convert else "XXL only"
    print(f"Done ({mode}). Generated files: {total} -> {output_dir}")


if __name__ == "__main__":
    main()

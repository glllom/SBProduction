from __future__ import annotations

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
    """Чистый генератор: формирует относительный путь и текст .xxl без касания диска."""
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


def build_library(
        output_dir: str | Path,
        families: Iterable[DoorFamilySpec] = DOOR_FAMILIES,
        converter: Optional[WinxisoConverter] = None,
        keep_xxl: bool = True,
        clean: bool = True,
) -> int:
    root = Path(output_dir).resolve()
    if clean and root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)

    count = 0
    for prog in iter_programs(families):
        xxl_path = root / prog.rel_path
        xxl_path.parent.mkdir(parents=True, exist_ok=True)
        # Xilog ожидает Windows-переносы строк (CRLF) и ANSI/cp1255 (для иврита)
        xxl_path.write_bytes(prog.xxl_code.replace("\n", "\r\n").encode("cp1255"))

        if converter is not None:
            converter.convert_file(xxl_path, keep_xxl=keep_xxl)

        count += 1

    return count


if __name__ == "__main__":
    OUTPUT_DIR = BASE_DIR / "BC"
    RUN_CONVERTER = True
    WINXISO_EXE = BASE_DIR / "Bin/Winxiso.exe"
    PREVIEW_BMP = BASE_DIR / "preview_accord.bmp"

    conv = WinxisoConverter(WINXISO_EXE, PREVIEW_BMP) if RUN_CONVERTER else None
    total = build_library(
        output_dir=OUTPUT_DIR,
        converter=conv,
        keep_xxl=not RUN_CONVERTER,
        clean=True,
    )
    print(f"Готово! Сгенерировано файлов: {total} -> {OUTPUT_DIR}")

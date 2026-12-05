from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Tuple

DIRECTION_MAP: Dict[str, int] = {
    "R": 1,
    "L": 2,
}


@dataclass(frozen=True)
class LockSpec:
    code: str  # имя папки и фрагмент имени файла (например, "magnet")
    template_name: str  # имя подпрограммы на станке (например, "Lock_Magnet.pgm")
    default_height: int = 1000


@dataclass(frozen=True)
class HingeSpec:
    code: str  # например, "h80"
    template_name: str  # например, "Hinge_80.pgm"


@dataclass(frozen=True)
class EngravingSpec:
    code: str  # например, "eng10"
    template_name: str  # например, "Eng_10.pgm"


@dataclass(frozen=True)
class DoorFamilySpec:
    code: str  # корневая папка модели (например, "STD")
    recipe: str  # имя рецепта из recipes.RECIPES
    dx: float  # базовая высота по умолчанию (мм)
    dy: float  # базовая ширина по умолчанию (мм)
    dz: float  # базовая толщина по умолчанию (мм)
    locks: Tuple[LockSpec, ...]
    hinges: Tuple[HingeSpec, ...]
    engravings: Tuple[EngravingSpec, ...]
    directions: Tuple[str, ...] = ("R", "L")  # 2 файла в каждой конечной папке
    extra_params: Dict[str, int | float] = field(default_factory=dict)


@dataclass(frozen=True)
class RecipeContext:
    family: DoorFamilySpec
    lock: LockSpec
    hinge: HingeSpec
    engraving: EngravingSpec
    direction: str  # "R" или "L"

    @property
    def direction_num(self) -> int:
        return DIRECTION_MAP[self.direction]


@dataclass(frozen=True)
class GeneratedProgram:
    rel_path: Path  # относительный путь к .xxl файлу
    xxl_code: str

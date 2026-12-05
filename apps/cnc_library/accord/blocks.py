from __future__ import annotations

from typing import Any

from .schema import EngravingSpec, HingeSpec, LockSpec

# Корень подпрограмм на станке (позже заменится на реальный путь Xilog)
TEMPLATES_ROOT = r"templates"


def _subprogram_path(category: str, name: str) -> str:
    return fr"{TEMPLATES_ROOT}\{category}\{name}"


def call_xs(
        path: str,
        x: Any = 0,
        y: Any = 0,
        z: Any = 0,
        **params: Any,
) -> str:
    """Формирует одну строку вызова подпрограммы XS."""
    parts = [f"XS X={x} Y={y} Z={z}", f'N="{path}"']
    for key, val in params.items():
        if val is not None:
            parts.append(f"{key}={val}")
    return " ".join(parts)


def block_test(direction_num: int) -> str:
    return call_xs(
        _subprogram_path("Others", "Test_DX_DY.pgm"),
        lock="lock",
        dir=direction_num,
    )


def block_lock(lock: LockSpec, direction_num: int, position: Any = "DZ/2") -> str:
    return call_xs(
        _subprogram_path("Locks", lock.template_name),
        x="lock",
        dir=direction_num,
        position=position,
        IF="lock>0",
    )


def block_hinges(hinge: HingeSpec, direction_num: int) -> str:
    return call_xs(
        _subprogram_path("Hinges", hinge.template_name),
        h1="h1",
        h2="h2",
        h3="h3",
        h4="h4",
        h5="h5",
        dir=direction_num,
    )


def block_engraving(engraving: EngravingSpec, face: int = 4) -> str:
    return call_xs(
        _subprogram_path("Engraving", engraving.template_name),
        _F=face,
        lock="lock",
    )

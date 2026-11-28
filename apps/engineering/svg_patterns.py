from __future__ import annotations

from typing import List


def get_all_svg_patterns() -> List:
    """Возвращает все прототипы с заполненным SVG-паттерном (у каждого есть .svg_content и .pattern_id)."""
    from apps.engineering.models.puzzles import PuzzleBlockPrototype

    return list(
        PuzzleBlockPrototype.objects.filter(
            fill_type=PuzzleBlockPrototype.FillType.PATTERN
        ).exclude(pattern_svg="")
    )

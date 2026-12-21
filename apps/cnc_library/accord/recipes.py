from __future__ import annotations

from typing import Callable, Dict

from . import blocks
from .builder import ProgramBuilder
from .schema import RecipeContext


def _init_base_builder(ctx: RecipeContext) -> ProgramBuilder:
    b = ProgramBuilder(dx=ctx.family.dx, dy=ctx.family.dy, dz=ctx.family.dz)
    b.add_param("lock", ctx.lock.default_height)
    b.add_param("h1", 0)
    b.add_param("h2", 0)
    b.add_param("h3", 0)
    b.add_param("h4", 0)
    b.add_param("h5", 0)
    for param_name, default_val in ctx.family.extra_params.items():
        b.add_param(param_name, default_val)
    return b


def build_standard_door(ctx: RecipeContext) -> str:
    b = _init_base_builder(ctx)
    b.add_line(blocks.block_test(ctx.direction_num))
    b.add_line(blocks.block_lock(ctx.lock, ctx.direction_num))
    b.add_line(blocks.block_hinges(ctx.hinge, ctx.direction_num))
    b.add_line(
        blocks.block_optional(
            category="Others",
            template_name="Guillotine.pgm",
            condition_param="guil",
        )
    )
    b.add_line(
        blocks.block_optional(
            category="Others",
            template_name="abloy_850.pgm",
            top=1,
            condition_param="ret",
        )
    )
    b.add_line(blocks.block_engraving(ctx.engraving, face=4))
    return b.build()


def build_hidden_door(ctx: RecipeContext) -> str:
    """Пример двери с нестандартным положением замка по толщине."""
    b = _init_base_builder(ctx)
    lock_pos = "DZ-14" if ctx.direction == "R" else "14"
    b.add_line(blocks.block_test(ctx.direction_num))
    b.add_line(blocks.block_lock(ctx.lock, ctx.direction_num, position=lock_pos))
    b.add_line(blocks.block_hinges(ctx.hinge, ctx.direction_num))
    b.add_line(blocks.block_engraving(ctx.engraving, face=4))
    return b.build()


def build_safety_door(ctx: RecipeContext) -> str:
    """Пример двери с дополнительным параметром фальца."""
    b = _init_base_builder(ctx)
    b.add_param("rebate", 10.3)
    b.add_line(blocks.block_test(ctx.direction_num))
    b.add_line(blocks.block_lock(ctx.lock, ctx.direction_num, position=27))
    b.add_line(blocks.block_hinges(ctx.hinge, ctx.direction_num))
    b.add_line(blocks.block_engraving(ctx.engraving, face=4))
    return b.build()


def build_sliding_door(ctx: RecipeContext) -> str:
    b = _init_base_builder(ctx)
    b.add_line(blocks.block_test(ctx.direction_num))
    b.add_line(blocks.block_lock(ctx.lock, ctx.direction_num))
    b.add_line(blocks.block_engraving(ctx.engraving, face=4))
    return b.build()


RECIPES: Dict[str, Callable[[RecipeContext], str]] = {
    "standard": build_standard_door,
    "hidden": build_hidden_door,
    "safety": build_safety_door,
    "sliding": build_sliding_door,

}

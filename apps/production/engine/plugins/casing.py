"""
Плагин подмены наличника (apps.production.engine.plugins.casing).

Назначение модуля:
    При активном кастомизаторе CASING заменяет базовый материал слота BOM.casing
    на альтернативный материал из Material.substitutes['casing'] до сборки SpecBOMItem.
"""

from __future__ import annotations

import copy

from .registry import BaseCustomizerPlugin, register_customizer


@register_customizer('CASING', label='החלפת הלבשה (שימוש בחומר חלופי)')
class CasingSubstitutePlugin(BaseCustomizerPlugin):
    """Переключает материал наличника в effective_bom по ключу substitutes['casing']."""

    priority = 50

    def on_before_bom(self, state, gc, cache) -> None:
        if not state.effective_bom:
            return
        current_casing = getattr(state.effective_bom, 'casing', None)
        if not current_casing:
            return

        cached_casing = cache.materials_by_id.get(current_casing.id, current_casing)
        substitute = cache.get_material_substitute(cached_casing, 'casing')
        if not substitute:
            return

        patched = copy.copy(state.effective_bom)
        patched.casing = substitute
        state.effective_bom = patched

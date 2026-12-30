"""Leaf downward extension customizer plugin (apps.production.engine.plugins.leaf_extension)."""

from __future__ import annotations

from apps.production.engine.calculators.geometry import (
    _calculate_cut_sheets,
    round_press_dimension,
)
from .registry import BaseCustomizerPlugin, register_customizer


@register_customizer('LEAF_EXTENSION', label='הארכת כנף (למטה)')
class LeafExtensionPlugin(BaseCustomizerPlugin):
    """Extends door leaf height downward (in cm) and recalculates press and cut sheet dimensions."""

    # Run first in on_geometry so subsequent plugins (e.g., wood edge) operate on the extended height.
    priority = 5

    def on_geometry(self, state, gc, cache) -> None:
        spec = state.spec
        if state.phase == 'phase1' or not spec.has_door or not spec.panel_dimensions:
            return

        raw_val = gc.par1 if gc.par1 not in (None, '') else gc.customizer.par1_value
        try:
            extension_cm = float(str(raw_val).strip().replace(',', '.')) if raw_val not in (None, '') else 0.0
        except (ValueError, TypeError):
            extension_cm = 0.0

        if extension_cm <= 0:
            state.add_error(f"ערך לא תקין בקסטומייזר '{gc.customizer.name}' — יש להזין הארכה בס\"מ (מספר חיובי)")
            return

        for panel in spec.panel_dimensions:
            if panel.get('height') is not None:
                panel['height'] = round(float(panel['height']) + extension_cm, 2)

        # Recalculate press dimensions using the updated panel heights.
        allowance = state.rules.press_allowance
        spec.press_dimensions = [
            {
                'width': round_press_dimension(
                    max(float(p.get('width') or 0), float(p.get('width_bottom') or 0)),
                    allowance,
                ),
                'height': round_press_dimension(float(p.get('height') or 0), allowance),
            }
            for p in spec.panel_dimensions
        ]

        _calculate_cut_sheets(state)

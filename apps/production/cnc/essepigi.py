"""
Essepigi CNC machine driver (apps.production.cnc.essepigi).
QR payload format: 33 positional comma-separated fields (default '0').
"""

from __future__ import annotations

from typing import Any, ClassVar

from apps.production.models import DoorLabel
from .registry import BaseMachineDriver, MachineContext, register_machine


def _fmt(val: Any, default: str = '0') -> str:
    """Formats a number without trailing zeros or returns default."""
    if val is None or val == '':
        return default
    if isinstance(val, bool):
        return '1' if val else '0'
    if isinstance(val, (int, float)):
        return f'{val:g}'
    return str(val).strip() or default


def _cm_to_mm_str(val: float | None) -> str:
    """Converts a coordinate from cm to mm for Essepigi (returns '0' if missing)."""
    if val is None:
        return '0'
    return _fmt(round(float(val) * 10.0, 2))


def _resolve_coord_mm(
        val_cm: float | None,
        panel_h_mm: float,
        rebate_offset_mm: float = 0.0,
) -> str:
    """
    Computes an X coordinate (lock / hinge) in mm for Essepigi:
      - None or 0 -> '0'
      - > 0       -> val_cm * 10 - rebate_offset_mm
      - < 0       -> panel_h_mm + val_cm * 10
    """
    if val_cm is None:
        return '0'
    val = float(val_cm)
    if val == 0:
        return '0'
    val_mm = round(val * 10.0, 2)
    if val_mm < 0:
        return _fmt(round(panel_h_mm + val_mm, 2))
    return _fmt(round(val_mm - rebate_offset_mm, 2))


@register_machine('ESSEPIGI', label='Essepigi')
class EssepigiDriver(BaseMachineDriver):
    """Driver generating positional CSV QR payloads for Essepigi machining centers."""

    SLOT_FIELD_OFFSET: ClassVar[int] = 22  # slot 1 -> fields[23], ..., slot 10 -> fields[32]
    FREE_MACHINING_SLOTS: ClassVar[tuple[int, ...]] = (2, 3, 4, 5, 6)
    VALID_CUSTOMIZER_SLOTS: ClassVar[range] = range(2, 11)

    def build_qr_payload(self, ctx: MachineContext) -> str:
        fields = ['0'] * 33

        # Fields 0..2: static customer token, order number, door mark.
        fields[0] = 'customer'
        fields[1] = str(ctx.order_number)
        fields[2] = str(ctx.item_mark)

        # Field 3: completion date.
        completion_date = ctx.draft.get('completion_date')
        if hasattr(completion_date, 'strftime'):
            fields[3] = completion_date.strftime('%d/%m/%y')
        elif completion_date:
            fields[3] = str(completion_date)

        # Panel dimensions (mm) and edge allowances (cm -> mm).
        base_h = float(ctx.height_mm or 0)
        base_w = float(ctx.width_mm or 0)
        has_rebate = bool(
            ctx.rebate
            or getattr(ctx.spec, 'rebate', False)
            or getattr(ctx.spec, 'edge_shape', False)
        )
        is_paint = bool(ctx.draft.get('is_paint'))
        family_code = str(ctx.draft.get('product_family_code') or '')

        is_hidden_edge = bool(getattr(ctx.spec, 'is_hidden_wood_edge', False))
        edge_t_cm = float(
            getattr(ctx.spec, 'edge_thickness', 0)
            or getattr(ctx.spec, 'wood_edge_thickness', 0)
            or 0
        )
        edge_t_mm = round(edge_t_cm * 10.0, 2) if edge_t_cm > 0 else 0.0

        raw_sides = getattr(ctx.spec, 'edge_sides', None)
        if raw_sides is None:
            raw_sides = getattr(ctx.spec, 'wood_edge_sides', 4) if getattr(ctx.spec, 'has_wood_edge', False) else 4
        edge_sides = int(raw_sides or 0)
        has_wood_edge = bool(getattr(ctx.spec, 'has_wood_edge', False))

        edge_adj_h_mm = round(3.0 * max(0, 4 - edge_sides), 2) if has_wood_edge else 0.0
        edge_w_mm = round(edge_t_mm * 2.0, 2)
        edge_h_mm = round(edge_t_mm * max(0, edge_sides - 2) - edge_adj_h_mm, 2)

        rebate_h_mm = 10.0 if has_rebate else 0.0
        rebate_w_mm = 20.0 if has_rebate else 0.0

        match ctx.label_type:
            case DoorLabel.LabelType.PRE_ROUGHING:
                # Label 0 (hidden wood edge): pre-roughing before applying hidden edge and covering.
                final_h = round(base_h - edge_h_mm, 2)
                final_w = round(base_w - edge_w_mm, 2)
                raw_h = round(final_h + 10.0, 2)
                raw_w = round(final_w + 10.0, 2)
            case DoorLabel.LabelType.ROUGHING:
                # Label 1: subtract non-hidden edge thickness; hidden edge is already applied after label 0.
                deduct_h = 0.0 if is_hidden_edge else edge_h_mm
                deduct_w = 0.0 if is_hidden_edge else edge_w_mm
                final_h = round(base_h - rebate_h_mm - deduct_h, 2)
                final_w = round(base_w - rebate_w_mm - deduct_w, 2)
                raw_h = round(base_h - deduct_h + 10.0, 2)
                raw_w = round(base_w - deduct_w + 10.0, 2)
            case _:
                # Label 2 (FINISHING): final panel size.
                final_h = round(base_h - rebate_h_mm, 2)
                final_w = round(base_w - rebate_w_mm, 2)
                raw_h = final_h
                raw_w = final_w

        # Fields 4..9: raw and final dimensions.
        fields[4] = _fmt(raw_h)
        fields[5] = _fmt(raw_w)
        fields[6] = _fmt(ctx.thickness_mm)
        fields[7] = _fmt(final_h)
        fields[8] = _fmt(final_w)
        fields[9] = _fmt(ctx.thickness_mm)

        is_roughing = ctx.label_type in (DoorLabel.LabelType.PRE_ROUGHING, DoorLabel.LabelType.ROUGHING)

        # Fields 10..11: working type (rebate) and opening direction.
        if not is_roughing:
            fields[10] = '1' if has_rebate else '2'

            item = getattr(ctx.state, 'item', None) if ctx.state else None
            base_dir = str(
                getattr(ctx.spec, 'direction_code', '')
                or getattr(ctx.spec, 'direction', '')
                or getattr(item, 'direction', '')
                or ''
            ).strip().upper()
            if base_dir:
                is_left = base_dir in ('L', 'LEFT', 'שמאל')
                if ctx.leaf_role == DoorLabel.LeafRole.PASSIVE:
                    is_left = not is_left
            else:
                draft_dir = str(ctx.draft.get('direction') or '').strip().upper()
                is_left = draft_dir in ('L', 'LEFT', 'שמאל')
            fields[11] = '0' if is_left else '1'

        # Field 12: constant delimiter.
        fields[12] = '999'

        customizer_entries = (
            self._collect_customizer_entries(ctx)
            if ctx.label_type == DoorLabel.LabelType.FINISHING
            else []
        )

        # Fields 13..22: lock and hinges (finishing label only).
        if ctx.label_type == DoorLabel.LabelType.FINISHING:
            lock_macro = ctx.macros.get('lock')
            hinge_macro = ctx.macros.get('hinge')

            # Field 13: lock macro (+ ordered suffixes from handle traits, params, and customizers).
            lock_code = self.resolve_lock_macro_name(ctx, customizer_entries, family_code=family_code)
            fields[13] = _fmt(lock_code)

            # Field 14: lock height (X coordinate, mm).
            fields[14] = _resolve_coord_mm(ctx.lock_height, final_h)

            # Field 15: lock Z coordinate (cm -> mm).
            lock_z = self._resolve_z_cm(lock_macro, family_code)
            fields[15] = _cm_to_mm_str(lock_z)

            # Field 16: hinge macro (+ paint_suffix when door is painted).
            hinge_code = hinge_macro.get_macro_name(self.code, family_code=family_code) if hinge_macro else ''
            if hinge_code and is_paint:
                paint_suffix = hinge_macro.get_param(self.code, 'paint_suffix', family_code=family_code)
                if paint_suffix not in (None, ''):
                    hinge_code += str(paint_suffix).strip()
            fields[16] = _fmt(hinge_code)

            # Fields 17..21: hinge 1..5 heights (X coordinates, mm).
            hinge_rebate_mm = 10.0 if has_rebate else 0.0
            for idx, h_cm in enumerate((ctx.hinge_heights or [])[:5]):
                fields[17 + idx] = _resolve_coord_mm(h_cm, final_h, rebate_offset_mm=hinge_rebate_mm)

                # Field 22: hinge Z coordinate (cm -> mm).
                hinge_z = self._resolve_z_cm(hinge_macro, family_code)
                fields[22] = _cm_to_mm_str(hinge_z)

        # Fields 23..32: Machining 1..10.
        if is_roughing:
            fields[23] = _fmt(ctx.cnc_program)
        else:
            # Field 23 (Machining 1): front engraving macro.
            front_obj = ctx.macros.get('front')
            if hasattr(front_obj, 'get_macro_name'):
                front_macro = front_obj.get_macro_name(self.code, family_code=family_code)
            else:
                front_macro = front_obj or ctx.draft.get('front_program_code') or ''
            fields[23] = _fmt(front_macro)

            # Fields 24..32 (Machining 2..10): auxiliary customizer macros.
            self._fill_machining_slots(fields, ctx, customizer_entries, family_code)

        return ','.join(fields)

    def _fill_machining_slots(
            self,
            fields: list[str],
            ctx: MachineContext,
            customizer_entries: list[tuple[Any, Any]],
            family_code: str,
    ) -> None:
        """Assigns auxiliary customizer macros to explicit slots (2..10) or free slots (2..6)."""
        assigned_names: set[str] = set()
        unassigned_macros: list[str] = []

        # Pass 1: macros with an explicit slot in JSON.
        for cmf, gc in customizer_entries:
            if self._is_hardware_role_macro(cmf, ctx):
                continue

            fname = self.resolve_customizer_macro_name(ctx, cmf, gc, family_code=family_code)
            if not fname or fname in assigned_names:
                continue

            raw_slot = self._get_param(cmf, 'slot', family_code=family_code)
            if raw_slot in (None, ''):
                unassigned_macros.append(fname)
                continue

            try:
                slot = int(raw_slot)
            except (ValueError, TypeError):
                if ctx.state:
                    ctx.state.add_error(f"Essepigi: סלוט לא תקין '{raw_slot}' עבור מאקרו '{fname}'")
                continue

            if slot not in self.VALID_CUSTOMIZER_SLOTS:
                if ctx.state:
                    ctx.state.add_error(f"Essepigi: סלוט לא מותר {slot} עבור מאקרו '{fname}' (מותר 2–10)")
                continue

            field_idx = self.SLOT_FIELD_OFFSET + slot
            if fields[field_idx] != '0':
                if ctx.state:
                    ctx.state.add_error(
                        f"Essepigi: התנגשות בסלוט Machining {slot} "
                        f"('{fields[field_idx]}' ו-'{fname}')"
                    )
                continue

            fields[field_idx] = _fmt(fname)
            assigned_names.add(fname)

        # Pass 2: macros without an explicit slot -> first free slot in 2..6.
        for fname in unassigned_macros:
            if fname in assigned_names:
                continue

            placed = False
            for slot in self.FREE_MACHINING_SLOTS:
                field_idx = self.SLOT_FIELD_OFFSET + slot
                if fields[field_idx] == '0':
                    fields[field_idx] = _fmt(fname)
                    assigned_names.add(fname)
                    placed = True
                    break

            if not placed and ctx.state:
                ctx.state.add_error(
                    f"Essepigi: אין סלוטים פנויים (Machining 2–6) עבור מאקרו '{fname}'"
                )

    def _resolve_z_cm(self, macro: Any, family_code: str) -> float | None:
        """
        Resolves the Z coordinate (in cm) for Essepigi from:
          1. macro.params['machine_parameters']['ESSEPIGI']['z']
          2. Fallback to standard get_param(self.code, 'z', family_code=family_code)

        Supports both scalar values and reverse family maps:
            {"0.4": ["f04", "f08"], "1.2": ["f03", "f07"]}
        """
        if not macro:
            return None

        raw_z: Any = None
        params = getattr(macro, 'params', None)
        if isinstance(params, dict):
            machine_params = params.get('machine_parameters')
            if isinstance(machine_params, dict):
                target = self.code.strip().upper()
                machine_cfg = next(
                    (
                        v for k, v in machine_params.items()
                        if isinstance(k, str) and k.strip().upper() == target and isinstance(v, dict)
                    ),
                    None,
                )
                if isinstance(machine_cfg, dict) and 'z' in machine_cfg:
                    raw_z = machine_cfg['z']

        if raw_z is None:
            raw_z = self._get_param(macro, 'z', family_code=family_code)

        if isinstance(raw_z, dict):
            fam_target = (family_code or '').strip().upper()
            if not fam_target:
                return None
            for z_key, families in raw_z.items():
                if isinstance(families, str):
                    fam_list = [families]
                elif isinstance(families, (list, tuple, set)):
                    fam_list = list(families)
                else:
                    continue

                if any(str(f).strip().upper() == fam_target for f in fam_list):
                    try:
                        return float(str(z_key).strip())
                    except (ValueError, TypeError):
                        return None
            return None

        if raw_z in (None, ''):
            return None

        try:
            return float(str(raw_z).strip())
        except (ValueError, TypeError):
            return None

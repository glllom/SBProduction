"""
Драйвер станка ЧПУ Essepigi (apps.production.cnc.essepigi).
Формат QR-кода: позиционный список параметров, разделённый запятой (по умолчанию "0").
"""

from __future__ import annotations

from django.core.exceptions import ObjectDoesNotExist

from apps.production.models import DoorLabel
from .registry import BaseMachineDriver, MachineContext, register_machine


def _fmt(val, default: str = "0") -> str:
    """Форматирует число без лишних нулей после точки или возвращает default."""
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, (int, float)):
        return f"{val:g}"
    return str(val).strip() or default


def _cm_to_mm_str(val: float | None) -> str:
    """Переводит координату из см в мм для Essepigi (если нет значения — '0')."""
    if val is None:
        return "0"
    return _fmt(round(float(val) * 10.0, 2))


@register_machine('ESSEPIGI', label='Essepigi')
class EssepigiDriver(BaseMachineDriver):
    """Драйвер формирования командных QR-строк для обрабатывающего центра Essepigi."""

    SLOT_FIELD_OFFSET = 22  # slot 1 -> fields[23], ..., slot 10 -> fields[32]
    FREE_MACHINING_SLOTS = (2, 3, 4, 5, 6)  # автозаполнение
    VALID_CUSTOMIZER_SLOTS = range(2, 11)  # допустимые слоты из JSON (2..10)

    def build_qr_payload(self, ctx: MachineContext) -> str:
        size = 33
        fields = ["0"] * size

        # Field 0 - Customer (embedded word)
        fields[0] = 'customer'
        # Field 1 - Order
        fields[1] = str(ctx.order_number)
        # Field 2 - Door number
        fields[2] = str(ctx.item_mark)

        # Field 3 - Order completion date
        completion_date = ctx.draft.get('completion_date')
        if hasattr(completion_date, 'strftime'):
            fields[3] = completion_date.strftime('%d/%m/%y')
        elif completion_date:
            fields[3] = str(completion_date)

        # Габариты (мм)
        base_h = float(ctx.height_mm or 0)
        base_w = float(ctx.width_mm or 0)
        has_rebate = bool(
            ctx.rebate
            or getattr(ctx.spec, 'rebate', False)
            or getattr(ctx.spec, 'edge_shape', False)
        )
        family_code = str(ctx.draft.get('product_family_code') or '')

        if ctx.label_type == DoorLabel.LabelType.PRE_ROUGHING:
            final_h = base_h + 10
            raw_h = final_h + 10
            final_w = base_w + 10
            raw_w = final_w + 10
        elif ctx.label_type == DoorLabel.LabelType.ROUGHING:
            final_h = base_h
            raw_h = final_h + 10
            final_w = base_w
            raw_w = final_w + 10
        else:
            final_h = base_h - (10 if has_rebate else 0)
            raw_h = final_h
            final_w = base_w - (20 if has_rebate else 0)
            raw_w = final_w

        # Field 4..9 - Raw & Final dimensions
        fields[4] = _fmt(raw_h)
        fields[5] = _fmt(raw_w)
        fields[6] = _fmt(ctx.thickness_mm)
        fields[7] = _fmt(final_h)
        fields[8] = _fmt(final_w)
        fields[9] = _fmt(ctx.thickness_mm)

        # Field 10 - Working type / Rebate
        if ctx.label_type in (DoorLabel.LabelType.PRE_ROUGHING, DoorLabel.LabelType.ROUGHING):
            fields[10] = "0"
        else:
            fields[10] = "1" if has_rebate else "2"

        # Field 11 - Direction
        direction = str(getattr(ctx.spec, 'direction', '') or ctx.draft.get('direction') or '').upper()
        if ctx.label_type in (DoorLabel.LabelType.PRE_ROUGHING, DoorLabel.LabelType.ROUGHING):
            fields[11] = "0"
        else:
            fields[11] = "0" if direction == 'L' else "1"

        # Field 12 - embedded "999"
        fields[12] = "999"

        customizer_entries = (
            self._collect_customizer_entries(ctx)
            if ctx.label_type == DoorLabel.LabelType.FINISHING
            else []
        )

        # Lock & Hinges (only for label_type == 2)
        if ctx.label_type == DoorLabel.LabelType.FINISHING:
            lock_macro = ctx.macros.get('lock')
            hinge_macro = ctx.macros.get('hinge')

            # Field 13 - lock's macro (+ суффиксы от модифицирующих кастомизаторов)
            lock_code = lock_macro.get_macro_name(self.code, family_code=family_code) if lock_macro else ''
            if lock_code:
                for cmf in customizer_entries:
                    suffix = cmf.get_param(self.code, 'lock_suffix', family_code=family_code)
                    if suffix not in (None, ''):
                        lock_code += str(suffix).strip()
            fields[13] = _fmt(lock_code)

            # Field 14 - lock's height (X coordinate, mm)
            if ctx.lock_height is not None:
                lock_mm = round(float(ctx.lock_height) * 10.0, 2)
                if lock_mm < 0:
                    lock_mm = round(final_h + lock_mm, 2)
                fields[14] = _fmt(lock_mm)

            # Field 15 - distance from side (Z coordinate, cm -> mm)
            lock_z = lock_macro.get_param(self.code, 'z', family_code=family_code) if lock_macro else None
            fields[15] = _cm_to_mm_str(lock_z)

            # Field 16 - hinge's macro
            hinge_code = hinge_macro.get_macro_name(self.code, family_code=family_code) if hinge_macro else ''
            fields[16] = _fmt(hinge_code)

            # Fields 17..21 - hinge_1..hinge_5 heights (X coordinates, mm)
            for idx, h_cm in enumerate((ctx.hinge_heights or [])[:5]):
                fields[17 + idx] = _cm_to_mm_str(h_cm)

            # Field 22 - distance from side (Z coordinate, cm -> mm)
            hinge_z = hinge_macro.get_param(self.code, 'z', family_code=family_code) if hinge_macro else None
            fields[22] = _cm_to_mm_str(hinge_z)

        # Fields 23..32 (Machining 1..10)
        if ctx.label_type in (DoorLabel.LabelType.PRE_ROUGHING, DoorLabel.LabelType.ROUGHING):
            fields[23] = _fmt(ctx.cnc_program)
        else:
            # Field 23 (Machining 1) — макрос фасада (FrontEngravingFile)
            front_obj = ctx.macros.get('front')
            if hasattr(front_obj, 'get_macro_name'):
                front_macro = front_obj.get_macro_name(self.code, family_code=family_code)
            else:
                front_macro = front_obj or ctx.draft.get('front_program_code') or ''
            fields[23] = _fmt(front_macro)

            # Fields 24..32 (Machining 2..10) — слоты из params["ESSEPIGI"]["slot"] или свободные 2–6
            self._fill_machining_slots(fields, ctx, customizer_entries, family_code)

        return ",".join(fields)

    @staticmethod
    def _collect_customizer_entries(ctx: MachineContext) -> list:
        """Собирает объекты CustomizerMacroFile для обязательных и групповых кастомизаторов."""
        state = ctx.state
        if not state:
            return []

        cached_map = getattr(ctx.cache, 'customizer_macros', None) if ctx.cache else None
        customizers = []
        seen_ids: set[int] = set()

        product = getattr(state, 'product', None)
        if product and ctx.cache:
            req_map = getattr(ctx.cache, 'required_customizers_by_product', None) or {}
            for cust in req_map.get(product.id, []):
                if cust.id not in seen_ids:
                    seen_ids.add(cust.id)
                    customizers.append(cust)

        for gc in getattr(state, 'customizers', None) or []:
            cust = getattr(gc, 'customizer', None)
            if cust and cust.id not in seen_ids:
                seen_ids.add(cust.id)
                customizers.append(cust)

        entries = []
        for cust in customizers:
            cmf = None
            if isinstance(cached_map, dict):
                cmf = cached_map.get(cust.id)
            else:
                try:
                    cmf = cust.macro_file
                except ObjectDoesNotExist:
                    cmf = None

            if cmf is not None:
                entries.append(cmf)

        return entries

    def _fill_machining_slots(
            self,
            fields: list[str],
            ctx: MachineContext,
            customizer_entries: list,
            family_code: str,
    ) -> None:
        """Раскладывает макросы добавок по слотам из JSON (2..10) и свободному пулу (2..6)."""
        assigned_names: set[str] = set()
        unassigned_macros: list[str] = []

        # Проход 1: макросы с явно заданным слотом (станок -> корень JSON)
        for cmf in customizer_entries:
            fname = cmf.get_macro_name(self.code, family_code=family_code)
            if not fname or fname in assigned_names:
                continue

            raw_slot = cmf.get_param(self.code, 'slot', family_code=family_code)
            if raw_slot in (None, ''):
                unassigned_macros.append(fname)
                continue

            try:
                slot = int(raw_slot)
            except (ValueError, TypeError):
                if ctx.state:
                    ctx.state.add_error(f"Essepigi: некорректный слот '{raw_slot}' для макроса '{fname}'")
                continue

            if slot not in self.VALID_CUSTOMIZER_SLOTS:
                if ctx.state:
                    ctx.state.add_error(f"Essepigi: недопустимый слот {slot} для макроса '{fname}'")
                continue

            field_idx = self.SLOT_FIELD_OFFSET + slot
            if fields[field_idx] != "0":
                if ctx.state:
                    ctx.state.add_error(
                        f"Essepigi: конфликт слота Machining {slot} "
                        f"('{fields[field_idx]}' и '{fname}')"
                    )
                continue

            fields[field_idx] = _fmt(fname)
            assigned_names.add(fname)

        # Проход 2: макросы без указанного слота -> первый свободный из 2..6
        for fname in unassigned_macros:
            if fname in assigned_names:
                continue

            placed = False
            for slot in self.FREE_MACHINING_SLOTS:
                field_idx = self.SLOT_FIELD_OFFSET + slot
                if fields[field_idx] == "0":
                    fields[field_idx] = _fmt(fname)
                    assigned_names.add(fname)
                    placed = True
                    break

            if not placed and ctx.state:
                ctx.state.add_error(
                    f"Essepigi: нет свободных слотов (Machining 2–6) для макроса '{fname}'"
                )

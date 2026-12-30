import copy
import math
from typing import Optional

from apps.catalog.models import Material
from .base import ItemRuntimeState
from ..cache import OrderReferenceCache
from ..schemas import SpecBOMItem

HARDWARE_SLOTS = (
    ('lock', 'מנעול', 'lock'),
    ('hinges', 'צירים', 'hinge'),
    ('additional', 'תוספות', 'additional'),
)

MATERIAL_SLOTS = (
    ('covering', 'כיסוי'),
    ('base', 'בסיס'),
    ('filling', 'מילוי'),
    ('panel_frame', 'panel_frame'),
    ('edge', 'קנט'),
    ('casing', 'הלבשה'),
    ('frame', 'משקוף'),
    ('profile1', 'פרופיל 1'),
    ('profile2', 'פרופיל 2'),
    ('profile3', 'פרופיל 3'),
    ('other1', 'אחר 1'),
    ('other2', 'אחר 2'),
    ('other3', 'אחר 3'),
    ('other4', 'אחר 4'),
    ('other5', 'אחר 5'),
)

CASING_MATERIAL_TYPES = {'casing', 'הלבשה'}


def _is_casing_material(material: Optional[Material]) -> bool:
    if not material:
        return False
    return (material.material_type or '').strip().lower() in CASING_MATERIAL_TYPES


def _format_edge_cm(val: float) -> str:
    val_r = round(float(val), 2)
    return str(int(val_r)) if val_r.is_integer() else f"{val_r:g}"


def apply_bom_substitutes(
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
        condition: str,
) -> None:
    """
    Подменяет все материалы в state.effective_bom, у которых в JSON `substitutes`
    задан ключ `condition` (например: 'double_door', 'outward', 'acoustic' и т.д.).
    """
    bom = state.effective_bom
    if not bom or not condition:
        return

    patched = None
    for slot_name, _ in MATERIAL_SLOTS:
        mat = getattr(bom, slot_name, None)
        if not mat:
            continue
        cached_mat = cache.materials_by_id.get(mat.id, mat)
        sub = cache.get_material_substitute(cached_mat, condition)
        if sub and sub.id != cached_mat.id:
            if patched is None:
                patched = copy.copy(bom)
            setattr(patched, slot_name, sub)

    if patched is not None:
        state.effective_bom = patched


def _apply_customizer_material_substitutes(
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
) -> None:
    """Автоматически применяет Material.substitutes по всем тегам активных кастомизаторов группы."""
    if not state.effective_bom or not state.customizers:
        return

    seen_tags = set()
    for gc in state.customizers:
        tag_str = (gc.customizer.tag or '').strip()
        for token in tag_str.replace(',', ' ').split():
            clean = token.strip().lower()
            if clean and clean not in seen_tags:
                seen_tags.add(clean)
                apply_bom_substitutes(state, cache, clean)


def calculate_bom(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    if not state.product or not state.effective_bom:
        return

    # Apply BOM overrides before resolving frame material so base color is preserved on the new frame group.
    _apply_bom_overrides(state, cache)
    _resolve_frame_material(state, cache)

    bom = state.effective_bom
    spec = state.spec
    bom_items = []
    profiles = []

    # 1. Материалы
    for slot_name, label in MATERIAL_SLOTS:
        if not spec.has_frame and slot_name in ('frame', 'casing'):
            continue
        if not spec.has_door and slot_name == 'edge':
            continue

        material = getattr(bom, slot_name, None)
        if not material:
            continue

        resolved_mat = _resolve_slot_material(state, cache, material, slot_name)
        qty = _get_consumption(bom, slot_name)
        if qty <= 0 or not resolved_mat:
            continue

        if not spec.has_frame and _is_casing_material(resolved_mat):
            continue

        if slot_name == 'edge' and not spec.has_wood_edge:
            edge_t = float(resolved_mat.thickness) if resolved_mat.thickness is not None else 0.0
            spec.edge_name = resolved_mat.name
            spec.edge_thickness = edge_t
            spec.edge_label = (
                f"{resolved_mat.name} [{_format_edge_cm(edge_t)}]"
                if edge_t > 0 else resolved_mat.name
            )

        if slot_name in ('profile1', 'profile2', 'profile3'):
            profiles.append(resolved_mat.name)

        # Подбор коробки по ширине стены (wall) и высоте комплекта (spec.height)
        if slot_name == 'frame':
            handled = _append_sized_frame_items(state, cache, bom_items, resolved_mat, label, slot_name, qty)
        elif slot_name == 'casing' or _is_casing_material(resolved_mat):
            handled = _append_sized_casing_items(state, cache, bom_items, resolved_mat, label, slot_name, qty)
        elif state.phase != 'phase1' and slot_name in ('covering', 'base') and spec.panel_dimensions:
            _append_sized_sheet_items(state, cache, bom_items, resolved_mat, label, slot_name, qty)
            handled = True
        else:
            handled = False

        if not handled:
            bom_items.append(
                SpecBOMItem(
                    type='material',
                    section=label,
                    item_name=resolved_mat.name,
                    sku=resolved_mat.sku or "",
                    common_name=resolved_mat.common_name or None,
                    quantity=qty,
                    tag=slot_name,
                    item_id=resolved_mat.id,
                )
            )

    # 3. Базовая фурнитура из BOM (lock / hinge / additional)
    spec.lock_id = None
    spec.lock_name = "N/A"
    spec.hinge_name = "N/A"

    for slot_name, label, tag in HARDWARE_SLOTS:
        val = getattr(bom, slot_name, None)
        if not val:
            continue
        hw_list = list(val.all()) if hasattr(val, 'all') else [val]
        for hw in hw_list:
            bom_items.append(
                SpecBOMItem(
                    type='hardware',
                    section=label,
                    item_name=hw.name,
                    sku=hw.sku or "",
                    common_name=hw.common_name or None,
                    quantity=1,
                    tag=tag,
                    item_id=hw.id,
                )
            )
            if tag == 'lock' and spec.lock_id is None:
                spec.lock_id = hw.id
                spec.lock_name = (hw.common_name or '').strip() or hw.name
            elif tag == 'hinge' and spec.hinge_name == "N/A":
                spec.hinge_name = (hw.common_name or '').strip() or hw.name
                state.hinge_hardware_id = hw.id

    # 4. Дополнительные аксессуары из кастомизаторов (только role == 'OTHER')
    for gc in state.customizers:
        c = gc.customizer
        if c.hardware and getattr(c.hardware, 'role', 'OTHER') == 'OTHER':
            cached_hw = cache.hardware_by_id.get(c.hardware_id, c.hardware)
            tag_str = (c.tag or "").upper()
            for hw in [cached_hw] + list(cached_hw.components.all()):
                bom_items.append(
                    SpecBOMItem(
                        type='hardware',
                        section=tag_str or 'Customizer',
                        item_name=hw.name,
                        sku=hw.sku or "",
                        common_name=hw.common_name or None,
                        quantity=1,
                        tag=tag_str,
                        item_id=hw.id,
                    )
                )

    if state.resolved_frame_material:
        rf = state.resolved_frame_material
        base = (rf.common_name or '').strip() or rf.name
        color_name = str(rf.color.name).strip() if getattr(rf, 'color', None) else ''
        # Append base profile color unless it is already present in the label.
        if color_name and color_name.lower() not in base.lower():
            spec.frame = f"{base} {color_name}"
        else:
            spec.frame = base

    spec.bom_items = bom_items
    spec.profiles = profiles


def _get_consumption(bom, slot_name: str) -> float:
    raw = getattr(bom, f"{slot_name}_consumption", None)
    if raw in (None, ''):
        return 0.0
    try:
        return float(raw)
    except (ValueError, TypeError):
        return 0.0


def _resolve_frame_material(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    if not state.spec.has_frame or not state.product:
        return

    bom_frame = getattr(state.effective_bom, 'frame', None)
    chosen = state.group.basic_color_frames

    material = bom_frame
    if chosen and bom_frame:
        bom_cn = (bom_frame.common_name or '').strip()
        chosen_cn = (chosen.common_name or '').strip()
        if chosen.id == bom_frame.id or (bom_cn and chosen_cn == bom_cn):
            material = chosen
        elif bom_cn and chosen.color_id:
            candidates = cache.materials_by_group_color.get((bom_cn, chosen.color_id), [])
            material = candidates[0] if candidates else bom_frame
    elif chosen and not bom_frame:
        material = chosen

    if not material:
        return

    material = cache.materials_by_id.get(material.id, material)
    if state.item.opening == 'OUT':
        sub = cache.get_material_substitute(material, 'outward')
        if sub:
            material = sub

    state.resolved_frame_material = material


def _apply_bom_overrides(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    if not state.effective_bom:
        return

    combined_materials = {}
    combined_pictograms = {}

    for gc in state.customizers:
        overrides = getattr(gc.customizer, 'bom_overrides', None)
        if not isinstance(overrides, dict) or not overrides:
            continue
        if isinstance(overrides.get('materials'), dict):
            combined_materials.update(overrides['materials'])
        if state.phase != 'phase1' and isinstance(overrides.get('pictograms'), dict):
            combined_pictograms.update(overrides['pictograms'])

    if not combined_materials and not combined_pictograms:
        return

    patched = copy.copy(state.effective_bom)

    for slot_name, raw_sku in combined_materials.items():
        if not hasattr(patched, slot_name):
            continue
        clean_sku = str(raw_sku).strip() if raw_sku else ""
        if not clean_sku:
            setattr(patched, slot_name, None)
        elif clean_sku in cache.materials_by_sku:
            setattr(patched, slot_name, cache.materials_by_sku[clean_sku])

    for slot_name, raw_name in combined_pictograms.items():
        if not hasattr(patched, slot_name):
            continue
        clean_name = str(raw_name).strip() if raw_name else ""
        if not clean_name:
            setattr(patched, slot_name, None)
        elif clean_name in cache.puzzle_presets_by_name:
            setattr(patched, slot_name, cache.puzzle_presets_by_name[clean_name])

    state.effective_bom = patched

    # Если кастомизатор переключил облицовку/пресет на формайку — обновляем finish_type
    if str(state.spec.finish_type or '').upper() in ('', 'PAINT'):
        formica_keywords = ('formica', 'פורמייקה', 'פורמיקה', 'hpl')
        cov = getattr(patched, 'covering', None)
        cov_preset = getattr(patched, 'covering_preset', None)
        override_names = [
            getattr(cov, 'name', '') if cov else '',
            getattr(cov, 'common_name', '') if cov else '',
            getattr(cov_preset, 'name', '') if cov_preset else '',
        ]
        if any(
                kw in str(val).lower()
                for val in override_names
                if val
                for kw in formica_keywords
        ):
            state.spec.finish_type = 'FORMICA'


def _resolve_slot_material(
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
        material: Material,
        slot_name: str,
) -> Optional[Material]:
    if slot_name == 'frame' and state.resolved_frame_material:
        return state.resolved_frame_material

    selected = state.resolved_frame_material or state.group.basic_color_frames
    cn = (material.common_name or '').strip()
    resolved = None
    if cn and selected:
        if (selected.common_name or '').strip() == cn:
            resolved = selected
        elif selected.color_id:
            candidates = cache.materials_by_group_color.get((cn, selected.color_id), [])
            if candidates:
                resolved = candidates[0]

    if resolved is None:
        resolved = cache.materials_by_id.get(material.id, material)

    if state.item.opening == 'OUT':
        sub = cache.get_material_substitute(resolved, 'outward')
        if sub:
            resolved = sub

    return resolved


def _append_sized_sheet_items(
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
        bom_items: list,
        original: Material,
        label: str,
        slot_name: str,
        total_qty: float,
) -> None:
    panels = state.spec.panel_dimensions
    cn = (original.common_name or '').strip()
    pool = cache.materials_by_group_color.get((cn, original.color_id), [])
    per_panel_qty = total_qty / len(panels)

    for i, panel in enumerate(panels):
        panel_h = float(panel.get('height') or 0)
        panel_w = max(float(panel.get('width') or 0), float(panel.get('width_bottom') or 0))
        suffix = f" (Panel {i + 1})" if len(panels) > 1 else ""

        suitable = next(
            (
                m for m in pool
                if m.length is not None and m.width is not None
                   and float(m.length) >= panel_h + 1.0
                   and float(m.width) >= panel_w
            ),
            None,
        )

        chosen = suitable or original
        bom_items.append(
            SpecBOMItem(
                type='material',
                section=f"{label}{suffix}",
                item_name=chosen.name,
                sku=chosen.sku or "",
                common_name=cn or None,
                quantity=per_panel_qty,
                tag=slot_name,
                item_id=chosen.id,
            )
        )
        if not suitable:
            state.add_error(f"לא נמצא לוח מתאים עבור {label}{suffix}")


def _round_to_nearest_even_up(val: float) -> float:
    """
    Округляет число до ближайшего чётного с приоритетом вверх на середине:
    10.6 -> 10.0, 11.0 -> 12.0, 11.1 -> 12.0.
    """
    return float(math.floor((float(val) / 2.0) + 0.5 + 1e-9) * 2)


def _append_height_split_items(
        state: ItemRuntimeState,
        bom_items: list,
        candidates: list[Material],
        cn: str,
        label: str,
        slot_name: str,
        total_qty: float,
        error_context: str,
) -> bool:
    """
    Общее правило подбора погонажа по габаритной высоте комплекта (spec.height):
      - целая часть consumption — из минимально подходящего по высоте (length >= door_h);
      - дробная часть consumption (верхняя перекладина) — из самого низкого в пуле.
    """
    door_h = float(state.spec.height or 0)
    if door_h <= 0:
        return False

    by_height = sorted(
        (m for m in candidates if m.length is not None and float(m.length) > 0),
        key=lambda m: (float(m.length), m.id),
    )
    if not by_height:
        return False

    shortest = by_height[0]
    suitable = next((m for m in by_height if float(m.length) >= door_h), None)
    if suitable is None:
        suitable = by_height[-1]
        state.add_error(f"לא נמצא חומר מתאים לגובה {door_h:g} עבור {error_context}")

    int_qty = float(math.floor(total_qty))
    frac_qty = round(total_qty - int_qty, 4)

    # Если верхняя перекладина и стойки попадают в один артикул — пишем одной строкой
    if int_qty > 0 and frac_qty > 0 and shortest.id == suitable.id:
        bom_items.append(
            SpecBOMItem(
                type='material',
                section=label,
                item_name=suitable.name,
                sku=suitable.sku or "",
                common_name=cn,
                quantity=total_qty,
                tag=slot_name,
                item_id=suitable.id,
            )
        )
        return True

    if int_qty > 0:
        bom_items.append(
            SpecBOMItem(
                type='material',
                section=label,
                item_name=suitable.name,
                sku=suitable.sku or "",
                common_name=cn,
                quantity=int_qty,
                tag=slot_name,
                item_id=suitable.id,
            )
        )

    if frac_qty > 0:
        bom_items.append(
            SpecBOMItem(
                type='material',
                section=f"{label} (עליון)",
                item_name=shortest.name,
                sku=shortest.sku or "",
                common_name=cn,
                quantity=frac_qty,
                tag=slot_name,
                item_id=shortest.id,
            )
        )

    return True


def _append_sized_frame_items(
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
        bom_items: list,
        original: Material,
        label: str,
        slot_name: str,
        total_qty: float,
) -> bool:
    """Подбор коробки по common_name + цвету, ширине (wall -> ближайшее чётное вверх) и высоте."""
    cn = (original.common_name or '').strip()
    if not cn:
        return False

    pool = list(cache.materials_by_group_color.get((cn, original.color_id), []))
    if len(pool) < 2:
        return False

    wall = float(state.spec.wall or 0)
    if wall <= 0:
        return False

    pool.sort(key=lambda m: (float(m.width or 0), float(m.length or 0), m.id))

    target_width = _round_to_nearest_even_up(wall)
    matched_width = [
        m for m in pool
        if m.width is not None and abs(float(m.width) - target_width) < 0.01
    ]
    if not matched_width:
        return False

    return _append_height_split_items(
        state=state,
        bom_items=bom_items,
        candidates=matched_width,
        cn=cn,
        label=label,
        slot_name=slot_name,
        total_qty=total_qty,
        error_context=f"{cn} (רוחב {target_width:g})",
    )


def _append_sized_casing_items(
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
        bom_items: list,
        original: Material,
        label: str,
        slot_name: str,
        total_qty: float,
) -> bool:
    """Подбор наличника по common_name + цвету и габаритной высоте комплекта (без фильтра по wall)."""
    cn = (original.common_name or '').strip()
    if not cn:
        return False

    pool = list(cache.materials_by_group_color.get((cn, original.color_id), []))
    if len(pool) < 2:
        return False

    return _append_height_split_items(
        state=state,
        bom_items=bom_items,
        candidates=pool,
        cn=cn,
        label=label,
        slot_name=slot_name,
        total_qty=total_qty,
        error_context=cn,
    )

import copy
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


def calculate_bom(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    if not state.product or not state.effective_bom:
        return

    _resolve_frame_material(state, cache)
    _apply_bom_overrides(state, cache)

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

        # Подбор формата листов (covering / base) под каждую створку в Фазе 2
        if state.phase != 'phase1' and slot_name in ('covering', 'base') and spec.panel_dimensions:
            _append_sized_sheet_items(state, cache, bom_items, resolved_mat, label, slot_name, qty)
        else:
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
        spec.frame = (rf.common_name or '').strip() or rf.name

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
    if state.phase == 'phase1' or not state.effective_bom:
        return

    combined_materials = {}
    combined_pictograms = {}

    for gc in state.customizers:
        overrides = getattr(gc.customizer, 'bom_overrides', None)
        if not isinstance(overrides, dict) or not overrides:
            continue
        if isinstance(overrides.get('materials'), dict):
            combined_materials.update(overrides['materials'])
        if isinstance(overrides.get('pictograms'), dict):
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
            state.add_error(f"No suitable sheet found for {label}{suffix}")

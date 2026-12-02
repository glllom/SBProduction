"""
Плагин деревянного канта (apps.production.engine.plugins.wood_edge).

Назначение модуля:
    Инкапсулирует всю логику деревянного канта (наружного и скрытого):
        - on_init: разбирает породу дерева (par1), тип канта (par2: hidden/outer),
          толщину строго в см (par3 или дефолт 2.0 / 1.7 / 1.0 см) и число сторон (par4).
        - on_geometry: пересчитывает заготовки на пресс (press_dimensions) с вычетом
          толщины канта по активным сторонам и округлением с шагом 0.5 см.
        - on_bom: добавляет итоговую строку 'קנט עץ' (tag='wood_edge') в spec.bom_items.

Приоритет:
    priority = 20 — выполняется после DoubleDoorPlugin (priority=10), чтобы корректно
    выбрать толщину скрытого канта для двустворчатых дверей (1.7 см vs 1.0 см).
"""

from __future__ import annotations

from apps.production.engine.calculators.geometry import round_press_dimension
from apps.production.engine.schemas import SpecBOMItem
from .registry import BaseCustomizerPlugin, register_customizer


@register_customizer('WOOD_EDGE', label='קנט עץ (חישוב פרס, BOM ומדבקה 0)')
class WoodEdgePlugin(BaseCustomizerPlugin):
    """Полный цикл расчёта наружного и скрытого деревянного канта (в сантиметрах)."""

    priority = 20

    @staticmethod
    def _fmt_cm(val: float) -> str:
        val_r = round(float(val), 2)
        return str(int(val_r)) if val_r.is_integer() else f"{val_r:g}"

    @staticmethod
    def _resolve_wood_edge_material(state, gc, cache, wood_type: str, is_hidden: bool, target_cm: float | None):
        """
        Подбирает материал деревянного канта по той же схеме, что и цвет коробок:
        1) прямой SKU= в par1;
        2) группа материалов по common_name (из bom_overrides.materials.edge или всех деревянных кантов)
           с фильтрацией по color.name / material.name под выбранную породу (par1).
        """
        raw_wood = (wood_type or '').strip()
        if raw_wood.upper().startswith('SKU='):
            sku = raw_wood.split('=', 1)[1].strip()
            return cache.materials_by_sku.get(sku)

        base_mat = None
        overrides = getattr(gc.customizer, 'bom_overrides', None)
        if isinstance(overrides, dict):
            mat_ov = overrides.get('materials')
            if isinstance(mat_ov, dict) and mat_ov.get('edge'):
                base_mat = cache.materials_by_sku.get(str(mat_ov['edge']).strip())

        if base_mat and (base_mat.common_name or '').strip():
            pool = list(cache.materials_by_common_name.get(base_mat.common_name.strip(), [base_mat]))
        else:
            pool = [
                m for m in cache.materials_by_id.values()
                if (m.material_type or '').strip().lower() == 'edge'
                   and 'pvc' not in f"{m.common_name or ''} {m.name or ''}".lower()
            ]

        if not pool:
            return base_mat

        wood_low = raw_wood.lower()
        if wood_low:
            matched = [
                m for m in pool
                if (m.color and wood_low in (m.color.name or '').lower())
                   or wood_low in (m.name or '').lower()
            ]
            if matched:
                pool = matched

        if len(pool) > 1 and target_cm is not None:
            by_thickness = [
                m for m in pool
                if m.thickness is not None and abs(float(m.thickness) - target_cm) < 0.05
            ]
            if by_thickness:
                pool = by_thickness

        if len(pool) > 1:
            mode_kw = ('סמוי', 'hidden', 'פנימי') if is_hidden else ('גלוי', 'חיצוני', 'outer')
            by_mode = [
                m for m in pool
                if any(kw in f"{m.common_name or ''} {m.name or ''}".lower() for kw in mode_kw)
            ]
            if by_mode:
                pool = by_mode

        return pool[0] if pool else base_mat

    def on_init(self, state, gc, cache) -> None:
        spec = state.spec
        if state.phase == 'phase1' or not spec.has_door:
            return

        c = gc.customizer

        # par1 — тип канта (סמוי / גלוי)
        edge_type_raw = str(gc.par1 if gc.par1 not in (None, '') else c.par1_value or '').strip().lower()
        is_hidden = any(k in edge_type_raw for k in ('hidden', 'סמוי', 'פנימי'))

        # par2 — толщина канта (в см, применяется только для גלוי)
        thickness_raw = gc.par2 if gc.par2 not in (None, '') else c.par2_value
        custom_thickness_cm = None
        if thickness_raw not in (None, ''):
            try:
                val = float(str(thickness_raw).replace(',', '.'))
                if val > 0:
                    custom_thickness_cm = val
            except (ValueError, TypeError):
                pass

        # par3 — количество сторон (2 / 3 / 4)
        sides_raw = gc.par3 if gc.par3 not in (None, '') else c.par3_value
        try:
            sides_count = int(sides_raw) if sides_raw else 4
        except (ValueError, TypeError):
            sides_count = 4
        if sides_count not in (2, 3, 4):
            sides_count = 4

        # par4 — порода дерева
        raw_wood_type = (gc.par4 if gc.par4 not in (None, '') else c.par4_value or '').strip()

        # Ивритская подпись породы (из par4_options, например 'beech' -> 'בוק')
        display_wood = (
            gc.get_parameter_display_value(4)
            if hasattr(gc, 'get_parameter_display_value')
            else ''
        )
        lookup_wood = (
            raw_wood_type
            if raw_wood_type.upper().startswith('SKU=')
            else (display_wood or raw_wood_type).strip()
        )

        # Целевая толщина для подбора материала в каталоге
        if not is_hidden:
            lookup_cm = custom_thickness_cm if custom_thickness_cm is not None else 2.0
        else:
            bom_edge = getattr(getattr(state, 'effective_bom', None), 'edge', None)
            bom_edge_is_wood = bool(
                bom_edge
                and (bom_edge.material_type or '').strip().lower() == 'edge'
                and 'pvc' not in f"{bom_edge.common_name or ''} {bom_edge.name or ''}".lower()
            )
            bom_t = float(bom_edge.thickness) if (bom_edge_is_wood and bom_edge.thickness is not None) else 0.0
            lookup_cm = bom_t if bom_t > 0 else 1.0

        wood_mat = self._resolve_wood_edge_material(state, gc, cache, lookup_wood, is_hidden, lookup_cm)
        if wood_mat and state.is_double:
            wood_mat = cache.get_material_substitute(wood_mat, 'double_door') or wood_mat
        state.resolved_wood_edge_material = wood_mat

        # Чистое имя породы для подписи
        if raw_wood_type.upper().startswith('SKU=') and wood_mat:
            wood_label = (wood_mat.color.name if wood_mat.color else wood_mat.name).strip()
        else:
            wood_label = (display_wood or raw_wood_type).strip()
        state.wood_edge_wood_type = wood_label

        # Итоговая толщина (par2 применяется только для גלוי)
        mat_t = float(wood_mat.thickness) if (wood_mat and wood_mat.thickness is not None) else 0.0
        if not is_hidden:
            thickness_cm = custom_thickness_cm if custom_thickness_cm is not None else (mat_t if mat_t > 0 else 2.0)
        else:
            thickness_cm = mat_t if mat_t > 0 else (1.7 if state.is_double else 1.0)

        spec.has_wood_edge = True
        spec.is_hidden_wood_edge = is_hidden
        spec.wood_edge_thickness = thickness_cm
        spec.wood_edge_sides = sides_count
        spec.wood_edge_type = 'hidden' if is_hidden else 'outer'

        # Унифицированные поля канта для спецификации и этикетки:
        # קנט בוק גלוי [2] / קנט בוק סמוי [1] / קנט בוק סמוי [1.7]
        mode_word = 'סמוי' if is_hidden else 'גלוי'
        base_title = f"קנט {wood_label}".strip() if wood_label else (wood_mat.name if wood_mat else "קנט עץ")
        if mode_word not in base_title:
            base_title = f"{base_title} {mode_word}"

        spec.edge_name = wood_mat.name if wood_mat else base_title
        spec.edge_thickness = thickness_cm
        spec.edge_sides = sides_count
        spec.edge_label = f"{base_title} [{self._fmt_cm(thickness_cm)}]"

    def on_geometry(self, state, gc, cache) -> None:
        """Вычитает толщину деревянного канта (в см) из размеров заготовок на пресс."""
        spec = state.spec
        if (
                state.phase == 'phase1'
                or not spec.has_wood_edge
                or spec.wood_edge_thickness <= 0
                or not spec.panel_dimensions
        ):
            return

        t_cm = spec.wood_edge_thickness
        sides = spec.wood_edge_sides
        allowance = state.rules.press_allowance

        adjusted_press = []
        for panel in spec.panel_dimensions:
            pw = max(float(panel.get('width') or 0), float(panel.get('width_bottom') or 0)) - (t_cm * 2)
            ph = float(panel.get('height') or 0) - t_cm * ((1 if sides > 2 else 0) + (1 if sides > 3 else 0))
            adjusted_press.append({
                'width': round_press_dimension(pw, allowance),
                'height': round_press_dimension(ph, allowance),
            })

        spec.press_dimensions = adjusted_press

    def on_bom(self, state, gc, cache) -> None:
        """Заменяет дефолтный кант (PVC) в BOM на деревянный кант."""
        spec = state.spec
        if state.phase == 'phase1' or not spec.has_wood_edge:
            return

        wood_mat = state.resolved_wood_edge_material
        we_hw = gc.customizer.hardware
        type_he = 'סמוי' if spec.is_hidden_wood_edge else 'חיצוני'
        thickness_disp = self._fmt_cm(spec.wood_edge_thickness)

        if wood_mat:
            item_name = f"{wood_mat.name} ({type_he}, {thickness_disp} ס\"מ, {spec.wood_edge_sides} צדדים)"
            sku = wood_mat.sku or ""
            common_name = wood_mat.common_name or None
            item_id = wood_mat.id
        else:
            item_name = (
                f"קנט עץ {state.wood_edge_wood_type} "
                f"({type_he}, {thickness_disp} ס\"מ, {spec.wood_edge_sides} צדדים)"
            ).strip()
            sku = (we_hw.sku or "") if we_hw else ""
            common_name = None
            item_id = we_hw.id if we_hw else None

        # Идемпотентная замена слота канта (убираем дефолтный PVC из BOM и старый wood_edge)
        spec.bom_items = [b for b in spec.bom_items if b.tag not in ('edge', 'wood_edge')]
        spec.bom_items.append(
            SpecBOMItem(
                type='material',
                section='קנט עץ',
                item_name=item_name,
                sku=sku,
                common_name=common_name,
                quantity=spec.wood_edge_sides,
                tag='edge',
                item_id=item_id,
            )
        )

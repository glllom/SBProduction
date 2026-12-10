from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from apps.catalog.models import Hardware, Material
from apps.engineering.models import BOM
from apps.engineering.schemas import EngineeringRulesConfig
from apps.orders.models import Order, OrderItem, OrderItemsGroup, OrderItemsGroupCustomizer
from ..cache import OrderReferenceCache
from ..schemas import ProductionSpec, SpecBOMItem, SpecCustomizerParam, SpecCustomizerReport

LABEL_CUSTOMIZER_TAGS = {'WINDOW', 'CUSTOM_ROUTING', 'DOOR_CNC', 'HARDWARE_EXTRA', 'ON_LABEL'}
ENGRAVING_TAGS = {'ENGRAVING', 'FRONT_ENGRAVING', 'FACE_MILLING'}


@dataclass
class ItemRuntimeState:
    """Transient calculation state for a single door (not persisted to JSON snapshot)."""

    item: OrderItem
    group: OrderItemsGroup
    order: Order
    product: Any
    phase: str
    rules: EngineeringRulesConfig
    customizers: list[OrderItemsGroupCustomizer]
    spec: ProductionSpec

    effective_bom: BOM | None = None
    resolved_frame_material: Material | None = None
    resolved_wood_edge_material: Material | None = None

    is_double: bool = False
    double_door_par1: float = 0.5
    double_door_par2: float = 0.0

    wood_edge_wood_type: str = ''

    lock_mode: str = 'WC'
    override_lock_height: float | None = None
    override_hinge_heights: list[float] | None = None
    hinge_hardware_id: int | None = None
    cylinder_hardware_id: int | None = None
    handle_hardware_id: int | None = None
    hardware_substitute_conditions: list[str] = field(default_factory=list)
    lock_alignment_meta: dict[str, Any] | None = None

    def add_error(self, message: str) -> None:
        if message not in self.spec.errors:
            self.spec.errors.append(message)

    def add_hardware_substitute_condition(self, condition: str) -> None:
        clean = str(condition or '').strip().lower()
        if clean and clean not in self.hardware_substitute_conditions:
            self.hardware_substitute_conditions.append(clean)

    def get_active_conditions(self) -> list[str]:
        """Returns active condition keys for production modifiers (e.g. 'outward', 'double_door')."""
        conditions: list[str] = []
        op = str(getattr(self.item, 'opening', '') or '').strip().upper()
        if op in ('OUT', 'OUTWARD', 'החוצה'):
            conditions.append('outward')
        if self.spec.is_double_door or self.is_double or self.find_customizers({'DOUBLE_DOOR'}):
            conditions.append('double_door')
        return conditions

    def find_customizers(self, tags: str | set[str]) -> list[OrderItemsGroupCustomizer]:
        tags_set = {tags.upper()} if isinstance(tags, str) else {t.upper() for t in tags}
        found: list[OrderItemsGroupCustomizer] = []
        for gc in self.customizers:
            tag_str = (gc.customizer.tag or '').upper()
            item_tags = {t.strip() for t in tag_str.replace(',', ' ').split() if t.strip()}
            if item_tags & tags_set:
                found.append(gc)
        return found

    def set_bom_hardware_slot(
            self,
            slot_tag: str,
            section: str,
            main_hw: Hardware | None,
            cache: OrderReferenceCache,
    ) -> None:
        """Idempotently replaces a hardware BOM slot (lock / cylinder / hinge / handle)."""
        target_tag = slot_tag.lower()
        self.spec.bom_items = [
            b for b in self.spec.bom_items
            if str(b.tag or '').lower() != target_tag
        ]
        if not main_hw:
            return

        cached_hw = cache.hardware_by_id.get(main_hw.id, main_hw)
        hw_list = [cached_hw] + list(cached_hw.components.all())
        for hw in hw_list:
            self.spec.bom_items.append(
                SpecBOMItem(
                    type='hardware',
                    section=section,
                    item_name=hw.name,
                    sku=hw.sku or '',
                    common_name=hw.common_name or None,
                    quantity=1,
                    tag=target_tag,
                    item_id=hw.id,
                )
            )


def init_item_state(
        item: OrderItem,
        cache: OrderReferenceCache,
        phase: str = 'phase2',
) -> ItemRuntimeState:
    """Creates ItemRuntimeState and populates base data, validation, appearance, and report customizers."""
    group = item.group
    order = group.order
    product = group.product
    rules = cache.rules_by_product.get(product.id, EngineeringRulesConfig()) if product else EngineeringRulesConfig()
    customizers = list(cache.customizers_by_group.get(group.id, []))

    spec = ProductionSpec(
        item_id=item.id,
        mark=item.mark or '',
        place=item.place or '',
        comment=item.comment or '',
        sketch_url=item.sketch.url if item.sketch else '',
        addition_cut=float(item.bottom_correction) if item.bottom_correction else None,
        is_special_detail=bool(getattr(group, 'is_special_detail', False)),
        leaf_thickness=rules.thickness or 4.0,
    )

    state = ItemRuntimeState(
        item=item,
        group=group,
        order=order,
        product=product,
        phase=phase,
        rules=rules,
        customizers=customizers,
        spec=spec,
        effective_bom=cache.boms_by_product.get(product.id) if product else None,
    )

    _populate_base_and_validate(state, cache)
    _populate_appearance(state)
    _format_report_customizers(state, cache)

    return state


def _populate_base_and_validate(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    item = state.item
    product = state.product
    spec = state.spec

    if not product:
        state.add_error('דגם מוצר לא נבחר')
        return

    spec.product_name = product.name
    spec.product_code = product.code
    spec.has_door = product.has_door
    spec.has_frame = product.has_frame
    spec.cut_coefficients = state.rules.cut_coefficients.model_dump(exclude_none=True)

    if product.product_family:
        spec.product_family = product.product_family.name
        if product.series:
            spec.series = product.series.name

    h = float(item.height or 0)
    w = float(item.width or 0)
    raw_wb = getattr(item, 'width_bottom', None)
    w_bottom = float(raw_wb) if raw_wb not in (None, '') else None
    if w_bottom is not None and w_bottom <= 0:
        w_bottom = None
    wall = float(item.wall or 0)

    if spec.has_door or spec.has_frame:
        if h <= 0:
            state.add_error('לא הוזן גובה תקין')
        if w <= 0:
            state.add_error('לא הוזן רוחב תקין')

    spec.height = h
    spec.width = w
    spec.width_bottom = w_bottom
    spec.wall = wall

    if spec.has_frame and wall <= 0:
        state.add_error('לא הוזן עובי קיר למשקוף')

    if spec.has_door:
        if not item.opening:
            state.add_error('לא נבחר כיוון פתיחה (פנימה/החוצה)')
        if not item.direction:
            state.add_error('לא נבחרה יד פתיחה (L/R)')

        if product.product_family and item.opening:
            allowed = getattr(product.product_family, 'allowed_direction', 'BOTH')
            op = str(item.opening).strip().upper()
            is_in = op in ('IN', 'INWARD', 'פנימה')
            is_out = op in ('OUT', 'OUTWARD', 'החוצה')
            if allowed == 'IN_ONLY' and not is_in:
                state.add_error('הדגם תומך בפתיחה פנימה בלבד (IN)')
            elif allowed == 'OUT_ONLY' and not is_out:
                state.add_error('הדגם תומך בפתיחה החוצה בלבד (OUT)')

    spec.direction_code = item.direction or ''
    spec.opening_code = item.opening or ''
    spec.direction = item.get_direction_display() if item.direction else ''
    spec.opening = item.get_opening_display() if item.opening else ''

    # Validate required customizers for the product model.
    group_cust_ids = {gc.customizer_id for gc in state.customizers}
    for req_cust in cache.required_customizers_by_product.get(product.id, []):
        if req_cust.id not in group_cust_ids:
            state.add_error(f"חסר קסטומייזר חובה '{req_cust.name}'")

    # Validate required parameters on attached customizers.
    for gc in state.customizers:
        c = gc.customizer
        for i in range(1, 6):
            if getattr(c, f'par{i}_required', False):
                val = getattr(gc, f'par{i}', None)
                if val is None or not str(val).strip():
                    p_label = getattr(c, f'par{i}_label') or f'פרמטר {i}'
                    state.add_error(f"בקסטומייזר '{c.name}' חסר ערך לשדה חובה '{p_label}'")


def _populate_appearance(state: ItemRuntimeState) -> None:
    group = state.group
    order = state.order
    product = state.product
    bom = state.effective_bom
    spec = state.spec

    series_obj = (
            group.series
            or (order.series if order else None)
            or (getattr(product, 'series', None) if product else None)
    )
    if series_obj:
        spec.series = series_obj.name

    front = group.front or getattr(order, 'front', None)
    spec.front_name = front.name if front else ''
    finish_type = str(getattr(front, 'finish_type', None) or '').strip().upper()

    # Infer FORMICA if finish_type is empty or default PAINT and keywords match BOM/series/model.
    if finish_type in ('', 'PAINT'):
        formica_keywords = ('formica', 'פורמייקה', 'פורמיקה', 'hpl')
        candidates = [
            spec.series,
            getattr(series_obj, 'code', '') if series_obj else '',
            spec.product_name,
            spec.product_code,
            spec.front_name,
        ]
        if bom:
            covering = getattr(bom, 'covering', None)
            covering_preset = getattr(bom, 'covering_preset', None)
            if covering:
                candidates.extend([
                    getattr(covering, 'name', ''),
                    getattr(covering, 'common_name', ''),
                ])
            if covering_preset:
                candidates.append(getattr(covering_preset, 'name', ''))

        if any(
                kw in str(val).lower()
                for val in candidates
                if val
                for kw in formica_keywords
        ):
            finish_type = 'FORMICA'

    spec.finish_type = finish_type or 'PAINT'

    if front:
        front_short = getattr(front, 'short_name', None) or getattr(front, 'code', None) or front.name
        spec.engraving_data = {
            'engraving_id': front.id,
            'icon_filename': str(front_short).strip(),
            'p1': None,
            'p2': None,
            'p3': None,
            'p4': None,
            'p5': None,
        }

    spec.color_panel_outside = group.effective_color_panel_outside or ''
    spec.color_panel_inside = group.effective_color_panel_inside or ''
    spec.color_frames = group.effective_color_frames or ''
    spec.panel_paint_option = group.panel_paint_option
    spec.frame_paint_option = group.frame_paint_option
    spec.basic_color_frames = str(group.basic_color_frames) if group.basic_color_frames else ''

    if order and order.handle:
        spec.handle_name = order.handle.name


def _format_report_customizers(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    spec = state.spec
    conditions = state.get_active_conditions()
    family = getattr(state.product, 'product_family', None) if state.product else None
    family_code = str(getattr(family, 'code', '') or '').strip()

    for gc in state.customizers:
        c = gc.customizer
        tag_str = (c.tag or '').upper()
        item_tags = {t.strip() for t in tag_str.replace(',', ' ').split() if t.strip()}

        prod_data = cache.customizer_macros.get(c.id)
        label_suffixes: list[str] = []
        if prod_data and conditions:
            _, label_suffixes = prod_data.resolve_modifiers(conditions, family_code=family_code)

        formatted = _build_customizer_report(gc, label_suffixes=label_suffixes)
        if item_tags & {'FRAMES_REPORT', 'FRAME_MODIFICATION'}:
            spec.frames_report_customizers.append(formatted)
        if item_tags & {'DOORS_REPORT'}:
            spec.doors_report_customizers.append(formatted)
        if item_tags & LABEL_CUSTOMIZER_TAGS:
            spec.label_customizers.append(formatted)
        if item_tags & ENGRAVING_TAGS:
            spec.engraving_data = _extract_engraving_dict(gc)


def _build_customizer_report(
        gc: OrderItemsGroupCustomizer,
        label_suffixes: list[str] | None = None,
) -> SpecCustomizerReport:
    c = gc.customizer
    params: list[SpecCustomizerParam] = []
    for i in range(1, 6):
        label = getattr(c, f'par{i}_label')
        if not label:
            continue
        val_order = getattr(gc, f'par{i}')
        val_default = getattr(c, f'par{i}_value')
        is_custom = False
        val = val_order
        if val is None or val == '':
            val = val_default
        elif val_default and val != val_default:
            is_custom = True

        if val:
            display_val = gc.get_parameter_display_value(i)
            params.append(SpecCustomizerParam(label=label, value=str(display_val), is_custom=is_custom))

    display_name = c.name
    if label_suffixes:
        suffix_str = ' '.join(label_suffixes)
        display_name = f'{display_name} {suffix_str}' if display_name else suffix_str

    return SpecCustomizerReport(id=c.id, code=c.code, name=display_name, tag=c.tag, params=params)


def _extract_engraving_dict(gc: OrderItemsGroupCustomizer) -> dict[str, Any]:
    c = gc.customizer
    short_name = getattr(c, 'short_name', None) or c.code or c.name
    raw_vals: list[Any] = []
    for i in range(1, 6):
        val = getattr(gc, f'par{i}', None)
        if val in (None, ''):
            val = getattr(c, f'par{i}_value', None)
        raw_vals.append(val if val not in (None, '') else None)

    return {
        'engraving_id': c.id,
        'icon_filename': str(short_name).strip(),
        'p1': raw_vals[0],
        'p2': raw_vals[1],
        'p3': raw_vals[2],
        'p4': raw_vals[3],
        'p5': raw_vals[4],
    }

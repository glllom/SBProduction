"""
Order verification report handler (apps.production.reports.verification).

Combines manager-entered order/group/item parameters (customizers, paint options,
and measurements) with resolved BOM hardware names, frame common_name, and calculated
lock/hinge heights from ProductionSpec.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any, Dict, List

from apps.orders.models import OrderItem, OrderItemsGroup
from .common import get_field
from .registry import BaseStationReport, ReportContext, register_report


def _fmt_num(val: Any) -> str:
    """Format numeric value without trailing .0."""
    if val in (None, ''):
        return ''
    try:
        num = float(val)
    except (ValueError, TypeError):
        return str(val)
    return str(int(num)) if num.is_integer() else f"{num:g}"


def _clean_hw_name(val: Any) -> str:
    name = str(val or '').strip()
    return '' if name.upper() == 'N/A' else name


def _parse_mark_sort_key(item: OrderItem) -> tuple:
    raw = str(item.mark or '').strip()
    if raw.isdigit():
        return (0, int(raw), item.id)
    return (1, raw, item.id)


def _extract_frame_common_name(spec: Any, group: OrderItemsGroup) -> str:
    """Resolve frame common_name without width/length-specific material suffix."""
    for b in get_field(spec, 'bom_items', []) or []:
        if get_field(b, 'tag', '') == 'frame' or get_field(b, 'section', '') == 'frame':
            cn = str(get_field(b, 'common_name') or '').strip()
            if cn:
                return cn

    if group.basic_color_frames:
        cn = (getattr(group.basic_color_frames, 'common_name', '') or '').strip()
        if cn:
            return cn

    return str(get_field(spec, 'frame', '') or '').strip()


def _extract_group_customizers(group: OrderItemsGroup) -> List[Dict[str, Any]]:
    """Extract all customizers attached to the group with their parameter values."""
    result: List[Dict[str, Any]] = []
    for gc in group.customizers.all():
        c = gc.customizer
        params: List[Dict[str, Any]] = []
        for i in range(1, 6):
            label = getattr(c, f'par{i}_label', None)
            if not label:
                continue
            val_order = getattr(gc, f'par{i}', None)
            val_default = getattr(c, f'par{i}_value', None)
            is_custom = False
            val = val_order
            if val is None or val == '':
                val = val_default
            elif val_default not in (None, '') and str(val) != str(val_default):
                is_custom = True

            if val not in (None, ''):
                display_val = gc.get_parameter_display_value(i)
                params.append({
                    'label': label,
                    'value': str(display_val),
                    'is_custom': is_custom,
                })

        result.append({
            'name': c.name,
            'code': c.code or '',
            'params': params,
        })
    return result


def _build_paint_info(group: OrderItemsGroup, finish_type: str) -> Dict[str, str]:
    """Build concise display strings for panel and frame finish/paint."""
    no_paint = OrderItemsGroup.PaintOption.NO_PAINT

    panel_parts: List[str] = []
    if group.panel_paint_option != no_paint:
        panel_parts.append(group.get_panel_paint_option_display())

    c_out = (group.effective_color_panel_outside or '').strip()
    c_in = (group.effective_color_panel_inside or '').strip()
    if c_out and c_in and c_in != c_out:
        panel_parts.append(f"חוץ: {c_out} | פנים: {c_in}")
    elif c_out:
        panel_parts.append(c_out)
    elif c_in:
        panel_parts.append(f"פנים: {c_in}")

    frame_parts: List[str] = []
    if group.basic_color_frames and getattr(group.basic_color_frames, 'color', None):
        frame_parts.append(str(group.basic_color_frames.color.name).strip())
    if group.frame_paint_option != no_paint:
        frame_parts.append(group.get_frame_paint_option_display())
    c_frame = (group.effective_color_frames or '').strip()
    if c_frame:
        frame_parts.append(c_frame)

    return {
        'finish_type': finish_type,
        'panel_paint': ' · '.join(panel_parts),
        'frame_paint': ' · '.join(frame_parts),
    }


def build_verification_groups_data(ctx: ReportContext) -> List[Dict[str, Any]]:
    """Build ordered per-group verification blocks from station specs and DB records."""
    spec_by_item_id: Dict[int, Any] = {}
    for spec in ctx.station_items or []:
        item_id = get_field(spec, 'item_id')
        if item_id is not None:
            spec_by_item_id[int(item_id)] = spec

    if not spec_by_item_id:
        return []

    db_items = list(
        OrderItem.objects.filter(id__in=spec_by_item_id.keys())
        .select_related(
            'group',
            'group__product',
            'group__product__product_family',
            'group__series',
            'group__front',
            'group__basic_color_frames',
            'group__basic_color_frames__color',
        )
        .prefetch_related('group__customizers__customizer')
        .order_by('group_id', 'id')
    )

    grouped_items: OrderedDict[int, Dict[str, Any]] = OrderedDict()
    for item in db_items:
        grp = item.group
        if grp.id not in grouped_items:
            grouped_items[grp.id] = {'group': grp, 'items': []}
        grouped_items[grp.id]['items'].append(item)

    result: List[Dict[str, Any]] = []
    order = ctx.order

    for entry in grouped_items.values():
        group: OrderItemsGroup = entry['group']
        items: List[OrderItem] = sorted(entry['items'], key=_parse_mark_sort_key)

        rows: List[Dict[str, Any]] = []
        lock_names: List[str] = []
        hinge_names: List[str] = []
        frame_names: List[str] = []
        finish_type = ''

        for item in items:
            spec = spec_by_item_id[item.id]
            lock_name = _clean_hw_name(get_field(spec, 'lock_name', ''))
            hinge_name = _clean_hw_name(get_field(spec, 'hinge_name', ''))
            frame_name = _extract_frame_common_name(spec, group)
            if not finish_type:
                finish_type = str(get_field(spec, 'finish_type', '') or '').upper()

            if lock_name and lock_name not in lock_names:
                lock_names.append(lock_name)
            if hinge_name and hinge_name not in hinge_names:
                hinge_names.append(hinge_name)
            if frame_name and frame_name not in frame_names:
                frame_names.append(frame_name)

            lock_height = get_field(spec, 'lock_height', None)
            hinge_heights = [h for h in (get_field(spec, 'hinge_heights', []) or []) if h is not None]
            hinge_heights_display = ' \\ '.join(_fmt_num(h) for h in hinge_heights) if hinge_heights else '-'

            is_custom_lock = item.custom_lock_height is not None
            is_custom_hinges = any(
                getattr(item, f'custom_hinge{i}', None) is not None for i in range(1, 6)
            )

            width_val = item.width if item.width is not None else get_field(spec, 'width')
            width_bottom_val = (
                item.width_bottom if item.width_bottom is not None else get_field(spec, 'width_bottom')
            )
            height_val = item.height if item.height is not None else get_field(spec, 'height')
            wall_val = item.wall if item.wall is not None else get_field(spec, 'wall')
            bottom_corr = (
                item.bottom_correction
                if item.bottom_correction is not None
                else get_field(spec, 'addition_cut')
            )

            opening_label = item.get_opening_display() if item.opening else (get_field(spec, 'opening', '') or '')
            direction_label = item.direction or (get_field(spec, 'direction', '') or '')

            rows.append({
                'mark': item.mark or '',
                'width': _fmt_num(width_val),
                'width_bottom': _fmt_num(width_bottom_val),
                'height': _fmt_num(height_val),
                'wall': _fmt_num(wall_val),
                'direction': direction_label,
                'opening': opening_label,
                'is_double_door': bool(get_field(spec, 'is_double_door', False)),
                'bottom_correction': _fmt_num(bottom_corr),
                'lock_name': lock_name,
                'lock_height': _fmt_num(lock_height) if lock_height is not None else '-',
                'is_custom_lock': is_custom_lock,
                'hinge_name': hinge_name,
                'hinge_heights': hinge_heights_display,
                'is_custom_hinges': is_custom_hinges,
                'comment': (item.comment or '').strip(),
                'has_sketch': bool(item.sketch),
            })

        series_obj = group.series or order.series or (group.product.series if group.product else None)
        front_obj = group.front or order.front
        paint_info = _build_paint_info(group, finish_type)

        result.append({
            'group_id': group.id,
            'product_name': group.product.name if group.product else f'קבוצה #{group.id}',
            'product_code': group.product.code if group.product else '',
            'series_name': series_obj.name if series_obj else '',
            'front_name': front_obj.name if front_obj else '',
            'frame_name': ' / '.join(frame_names),
            'batch_number': group.batch_number,
            'is_split_installation': group.is_split_installation,
            'is_special_detail': bool(getattr(group, 'is_special_detail', False)),
            'panel_paint': paint_info['panel_paint'],
            'frame_paint': paint_info['frame_paint'],
            'finish_type': paint_info['finish_type'],
            'customizers': _extract_group_customizers(group),
            'lock_names_display': ' / '.join(lock_names) or 'ללא',
            'hinge_names_display': ' / '.join(hinge_names) or 'ללא',
            'has_multiple_locks': len(lock_names) > 1,
            'has_multiple_hinges': len(hinge_names) > 1,
            'items_count': len(rows),
            'items': rows,
        })

    return result


@register_report('verification', label='דו"ח ביקורת הזמנה', aliases=('order_verification',))
class VerificationStationReport(BaseStationReport):
    """Universal portrait order verification report attached to the VERIFICATION station."""

    include_template = 'production/includes/report_verification.html'
    is_portrait = True
    default_label = 'דו"ח ביקורת הזמנה'

    def get_extra_context(self, ctx: ReportContext) -> Dict[str, Any]:
        return {
            'groups_data': build_verification_groups_data(ctx),
        }

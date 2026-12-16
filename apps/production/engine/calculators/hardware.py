from __future__ import annotations

import collections
import math
from typing import Any

from apps.catalog.models import Hardware
from .base import ItemRuntimeState
from ..cache import OrderReferenceCache

LOCK_ALIGNMENT_ERROR = "לא ניתן לקבוע גובה מנעול אוטומטית עבור חלק מהדלתות — נא להגדיר ידנית"


def calculate_hardware(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    if not state.spec.has_door:
        state.spec.lock_height = None
        state.spec.hinge_heights = []
        state.spec.hinge_heights_on_frame = []
        return

    _resolve_lock(state, cache)
    _resolve_handle(state, cache)
    _resolve_hinges(state, cache)
    _apply_hardware_substitutes(state, cache)
    _calculate_lock_position(state, cache)
    _calculate_hinge_positions(state, cache)
    _calculate_frame_positions(state)


def align_batch_lock_heights(batch_states: list[ItemRuntimeState]) -> None:
    """Aligns lock heights within the same LockStandardHeight rule across a batch."""
    buckets: dict[int, list[tuple[ItemRuntimeState, dict[str, Any]]]] = collections.defaultdict(list)

    for st in batch_states:
        spec = st.spec
        if not spec.has_door or not spec.lock_id or spec.lock_height is None or spec.lock_height <= 0:
            continue
        meta = st.lock_alignment_meta or {}
        if meta.get('is_manual'):
            continue
        rule = meta.get('rule')
        if not rule or rule.get('step', 0) <= 0 or rule.get('alignment_tolerance', 0) <= 0:
            continue
        buckets[rule['id']].append((st, rule))

    for bucket in buckets.values():
        if len(bucket) >= 2:
            _process_alignment_bucket(bucket)


def _process_alignment_bucket(bucket: list[tuple[ItemRuntimeState, dict[str, Any]]]) -> None:
    bucket.sort(key=lambda pair: (float(pair[0].spec.height or 0), pair[0].spec.item_id))
    rule = bucket[0][1]
    tolerance = float(rule['alignment_tolerance'])
    base_h = float(rule['base_door_height'])
    base_lock = float(rule['base_lock_height'])
    step = float(rule['step'])

    def _has_pair_conflict(st1: ItemRuntimeState, st2: ItemRuntimeState) -> bool:
        return (
                (float(st2.spec.height or 0) - float(st1.spec.height or 0)) < tolerance
                and st1.spec.lock_height != st2.spec.lock_height
        )

    if not any(_has_pair_conflict(bucket[i][0], bucket[i + 1][0]) for i in range(len(bucket) - 1)):
        return

    clusters: list[list[ItemRuntimeState]] = [[bucket[0][0]]]
    for i in range(1, len(bucket)):
        prev_st, curr_st = bucket[i - 1][0], bucket[i][0]
        if (float(curr_st.spec.height or 0) - float(prev_st.spec.height or 0)) < tolerance:
            clusters[-1].append(curr_st)
        else:
            clusters.append([curr_st])

    for cluster in clusters:
        if len(cluster) < 2:
            continue
        target_lock_h = min(float(st.spec.lock_height) for st in cluster)
        threshold_h = base_h + round((target_lock_h - base_lock) / step) * step

        for st in cluster:
            if float(st.spec.lock_height) == target_lock_h:
                continue
            if abs(float(st.spec.height or 0) - threshold_h) <= tolerance:
                st.spec.lock_height = target_lock_h
                st.spec.lock_height_on_frame = target_lock_h + float(st.spec.leaf_top_clearance or 0)

    for i in range(len(bucket) - 1):
        st1, st2 = bucket[i][0], bucket[i + 1][0]
        if _has_pair_conflict(st1, st2):
            st1.add_error(LOCK_ALIGNMENT_ERROR)
            st2.add_error(LOCK_ALIGNMENT_ERROR)


# ---------------------------------------------------------------------------
# Hardware slot mutators
# ---------------------------------------------------------------------------

def _hw_display_name(hw: Hardware) -> str:
    return (hw.common_name or '').strip() or hw.name


def _get_lock_mode(hw: Hardware | None) -> str:
    return str(hw.get_prop('lock_mode') or '').strip().upper() if hw else ''


def _set_lock(state: ItemRuntimeState, hw: Hardware | None, cache: OrderReferenceCache) -> None:
    state.spec.lock_id = hw.id if hw else None
    state.spec.lock_name = _hw_display_name(hw) if hw else ''
    state.set_bom_hardware_slot('lock', 'מנעול', hw, cache)


def _set_cylinder(state: ItemRuntimeState, hw: Hardware | None, cache: OrderReferenceCache) -> None:
    state.cylinder_hardware_id = hw.id if hw else None
    state.set_bom_hardware_slot('cylinder', 'צילינדר', hw, cache)


def _set_handle(state: ItemRuntimeState, hw: Hardware | None, cache: OrderReferenceCache) -> None:
    state.handle_hardware_id = hw.id if hw else None
    state.spec.handle_name = hw.name if hw else ''
    state.set_bom_hardware_slot('handle', 'ידיות', hw, cache)


def _set_hinge(state: ItemRuntimeState, hw: Hardware | None, cache: OrderReferenceCache) -> None:
    state.hinge_hardware_id = hw.id if hw else None
    state.spec.hinge_name = _hw_display_name(hw) if hw else ''
    if not hw:
        state.spec.hinge_heights = []
    state.set_bom_hardware_slot('hinge', 'צירים', hw, cache)


# ---------------------------------------------------------------------------
# Value & parameter helpers
# ---------------------------------------------------------------------------

def _to_float(val: Any) -> float | None:
    if val in (None, ''):
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _to_nonzero_float(val: Any) -> float | None:
    num = _to_float(val)
    return num if (num is not None and num != 0) else None


def _filter_positive_floats(values: list[Any] | None) -> list[float]:
    if not values:
        return []
    result: list[float] = []
    for val in values:
        num = _to_float(val)
        if num is not None and num > 0:
            result.append(num)
    return result


def _get_param_value(gc: Any, index: int) -> Any:
    val = getattr(gc, f'par{index}', None)
    if val not in (None, ''):
        return val
    return getattr(gc.customizer, f'par{index}_value', None)


def _extract_lock_height(gc: Any) -> float | None:
    c = gc.customizer
    for i in range(1, 6):
        if (getattr(c, f'par{i}_options', '') or '').strip():
            continue
        label = (getattr(c, f'par{i}_label', '') or '').lower()
        if 'גובה' in label or 'height' in label:
            num = _to_nonzero_float(_get_param_value(gc, i))
            if num is not None:
                return num
    return None


def _extract_option_param(gc: Any) -> str:
    """Returns the selected value from the closed dropdown option parameter (par1..par5)."""
    c = gc.customizer
    for i in range(1, 6):
        if not (getattr(c, f'par{i}_options', '') or '').strip():
            continue
        val = _get_param_value(gc, i)
        if val not in (None, ''):
            return str(val).strip()
    return ''


def _has_extra_hinge_customizer(state: ItemRuntimeState, cache: OrderReferenceCache) -> bool:
    family = getattr(state.product, 'product_family', None) if state.product else None
    family_code = str(getattr(family, 'code', '') or '').strip()

    for gc in state.customizers:
        prod_data = cache.customizer_macros.get(gc.customizer_id)
        if prod_data and bool(prod_data.get_param('', 'extra_hinge', family_code=family_code)):
            return True
    return False


# ---------------------------------------------------------------------------
# Hardware selection
# ---------------------------------------------------------------------------

def _resolve_lock_mode(
        curr_lock: Hardware | None,
        option_val: str,
        cache: OrderReferenceCache,
) -> tuple[str, Hardware | None]:
    if not option_val:
        return _get_lock_mode(curr_lock) or 'WC', None

    sku = option_val[4:].strip() if option_val.upper().startswith('SKU=') else option_val
    cyl_hw = cache.hardware_by_sku.get(sku)
    if cyl_hw and cyl_hw.role == Hardware.HardwareRole.CYLINDER:
        return _get_lock_mode(cyl_hw) or 'CYLINDER', cyl_hw

    return option_val.upper(), None


def _resolve_lock(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    lock_customizers = state.find_customizers({'LOCK'})
    option_val = ''

    if lock_customizers:
        gc = lock_customizers[-1]
        hw = gc.customizer.hardware
        _set_lock(state, hw, cache)
        state.override_lock_height = _extract_lock_height(gc) if hw else None
        option_val = _extract_option_param(gc) if hw else ''
    elif not state.spec.lock_id:
        _set_lock(state, None, cache)

    if not state.spec.lock_id:
        _set_cylinder(state, None, cache)
        state.lock_mode = 'NONE'
        return

    curr_lock = cache.hardware_by_id.get(state.spec.lock_id)
    target_mode, cylinder_hw = _resolve_lock_mode(curr_lock, option_val, cache)

    state.lock_mode = target_mode
    _set_cylinder(state, cylinder_hw, cache)

    matched_lock = cache.find_hardware_variant(curr_lock, 'LOCK', target_mode, match_color=False)
    if matched_lock and matched_lock.id != state.spec.lock_id:
        _set_lock(state, matched_lock, cache)


def _resolve_handle(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    lock_hw = cache.hardware_by_id.get(state.spec.lock_id) if state.spec.lock_id else None
    raw_has_handle = lock_hw.get_prop('has_handle') if lock_hw else None
    has_handle = bool(lock_hw) and (raw_has_handle is None or bool(raw_has_handle))
    state.spec.has_handle = has_handle

    if not has_handle or not state.order.handle_id:
        _set_handle(state, None, cache)
        return

    lock_mode = state.lock_mode or _get_lock_mode(lock_hw)
    base_handle = cache.hardware_by_id.get(state.order.handle_id, state.order.handle)
    eff_handle = cache.find_hardware_variant(base_handle, 'HANDLE', lock_mode, match_color=True)
    _set_handle(state, eff_handle, cache)


def _resolve_hinges(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    hinge_customizers = state.find_customizers({'HINGES'})
    if hinge_customizers:
        gc = hinge_customizers[-1]
        hw = gc.customizer.hardware
        _set_hinge(state, hw, cache)
        heights = _filter_positive_floats([_get_param_value(gc, i) for i in range(1, 6)]) if hw else []
        state.override_hinge_heights = heights or None
        return

    if not state.hinge_hardware_id:
        _set_hinge(state, None, cache)


# ---------------------------------------------------------------------------
# Hardware substitutes
# ---------------------------------------------------------------------------

def _collect_substitute_conditions(state: ItemRuntimeState) -> list[str]:
    """Collects active condition keys from door state, customizer tags, and plugins."""
    raw = state.get_active_conditions()

    for gc in state.customizers:
        tag_str = (gc.customizer.tag or '').strip()
        raw.extend(token.lower() for token in tag_str.replace(',', ' ').split() if token)

    raw.extend(str(cond).strip().lower() for cond in state.hardware_substitute_conditions if str(cond or '').strip())
    return list(dict.fromkeys(raw))


def _resolve_substituted_hw(
        hw: Hardware | None,
        conditions: list[str],
        family_code: str | None,
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
) -> Hardware | None:
    """Sequentially applies matching substitutes from properties['substitutes'] without loops."""
    if not hw or not conditions:
        return hw

    current = cache.hardware_by_id.get(hw.id, hw)
    visited = {current.id}

    for cond in conditions:
        sub = cache.get_hardware_substitute(
            current,
            cond,
            family_code=family_code,
            product_model=state.product,
        )
        if sub and sub.id not in visited:
            current = sub
            visited.add(sub.id)

    return current


def _apply_hardware_substitutes(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    """Applies properties['substitutes'] to active hardware slots before calculating positions."""
    conditions = _collect_substitute_conditions(state)
    if not conditions:
        return

    family = getattr(state.product, 'product_family', None) if state.product else None
    family_code = getattr(family, 'code', None)

    def _find_sub(hw_id: int | None) -> Hardware | None:
        if not hw_id:
            return None
        curr = cache.hardware_by_id.get(hw_id)
        resolved = _resolve_substituted_hw(curr, conditions, family_code, state, cache)
        return resolved if (resolved and resolved.id != hw_id) else None

    if sub_lock := _find_sub(state.spec.lock_id):
        sub_lock = cache.find_hardware_variant(sub_lock, 'LOCK', state.lock_mode, match_color=False)
        _set_lock(state, sub_lock, cache)
        _resolve_handle(state, cache)

    if sub_cyl := _find_sub(state.cylinder_hardware_id):
        _set_cylinder(state, sub_cyl, cache)

    if sub_handle := _find_sub(state.handle_hardware_id):
        sub_handle = cache.find_hardware_variant(sub_handle, 'HANDLE', state.lock_mode, match_color=True)
        _set_handle(state, sub_handle, cache)

    if sub_hinge := _find_sub(state.hinge_hardware_id):
        _set_hinge(state, sub_hinge, cache)


# ---------------------------------------------------------------------------
# Position calculations
# ---------------------------------------------------------------------------

def _calculate_lock_position(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    spec = state.spec
    item = state.item
    if not spec.lock_id:
        spec.lock_height = None
        return

    manual_height = _to_nonzero_float(item.custom_lock_height) or _to_nonzero_float(state.override_lock_height)
    if manual_height is not None:
        spec.lock_height = manual_height
        state.lock_alignment_meta = {'is_manual': True, 'rule': None}
        return

    std_height, rule_meta = _resolve_std_lock_height(state, cache)
    if not std_height:
        state.add_error(f"לא נמצא גובה תקני למנעול '{spec.lock_name}' (דלת מס' {item.mark or item.id})")
        return

    spec.lock_height = std_height
    state.lock_alignment_meta = {'is_manual': False, 'rule': rule_meta}


def _resolve_std_lock_height(
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
) -> tuple[float | None, dict[str, Any] | None]:
    if not state.product or not state.product.product_family_id or not state.spec.lock_id:
        return None, None

    std = cache.lock_rules.get((state.product.product_family_id, state.spec.lock_id))
    if not std:
        return None, None

    door_h = float(state.item.height or 0)
    base_h = float(std.base_door_height)
    base_lock = float(std.base_lock_height)
    step = float(std.step)
    tolerance = float(getattr(std, 'alignment_tolerance', 2.5) or 0)

    if base_lock < 0:
        return base_lock, None

    intervals = math.ceil((door_h - base_h) / step) if step > 0 else 0
    return float(base_lock + intervals * step), {
        'id': std.id,
        'base_door_height': base_h,
        'base_lock_height': base_lock,
        'step': step,
        'alignment_tolerance': tolerance,
    }


def _resolve_std_hinge_heights(state: ItemRuntimeState, cache: OrderReferenceCache) -> list[float] | None:
    spec = state.spec
    item = state.item
    door_h = float(item.height or 0)
    family_id = state.product.product_family_id if state.product else None
    rules = cache.hinge_rules.get((family_id, state.hinge_hardware_id), []) if family_id else []
    matching = sorted(
        (r for r in rules if float(r.min_height) <= door_h <= float(r.max_height)),
        key=lambda r: (int(r.hinge_count or 0), r.id),
    )

    if not matching:
        state.add_error(f"לא נמצאו גבהים תקניים לצירים עבור '{spec.hinge_name}' (דלת מס' {item.mark or item.id})")
        return None

    std = matching[0]
    if _has_extra_hinge_customizer(state, cache):
        max_rule = matching[-1]
        if len(matching) < 2 or int(max_rule.hinge_count or 0) <= int(std.hinge_count or 0):
            state.add_error(
                f"לא נמצא סט צירים מורחב (ציר נוסף) עבור '{spec.hinge_name}' "
                f"לגובה {door_h:g} (דלת מס' {item.mark or item.id})"
            )
            return None
        std = max_rule

    heights = _filter_positive_floats([getattr(std, f'value{i}', None) for i in range(1, 6)])
    if not heights:
        state.add_error(f"לא נמצאו גבהים תקניים לצירים עבור '{spec.hinge_name}' (דלת מס' {item.mark or item.id})")
        return None
    return heights


def _calculate_hinge_positions(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    spec = state.spec
    item = state.item
    if not state.hinge_hardware_id:
        spec.hinge_heights = []
        return

    item_heights = _filter_positive_floats([getattr(item, f'custom_hinge{i}', None) for i in range(1, 6)])
    heights = (
            item_heights
            or _filter_positive_floats(state.override_hinge_heights)
            or _resolve_std_hinge_heights(state, cache)
    )
    if heights is None:
        return

    if len(heights) == 1:
        state.add_error(f"נדרשים לפחות 2 צירים לדלת מס' {item.mark or item.id} (הוגדר ציר 1)")
        return

    spec.hinge_heights = heights


def _calculate_frame_positions(state: ItemRuntimeState) -> None:
    spec = state.spec
    top_clearance = float(spec.leaf_top_clearance or 0)

    if spec.lock_height is not None:
        spec.lock_height_on_frame = (
            spec.lock_height if spec.lock_height < 0 else spec.lock_height + top_clearance
        )
    spec.hinge_heights_on_frame = [h + top_clearance for h in spec.hinge_heights]

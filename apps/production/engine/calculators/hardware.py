import collections
import math
from typing import List, Optional, Tuple

from apps.catalog.models import Hardware
from .base import ItemRuntimeState
from ..cache import OrderReferenceCache

MODE_LABELS = {
    'WC': 'תפוס/פנוי',
    'CYLINDER': 'צילינדר',
    'KEY': 'מפתח אפס',
    'NONE': 'ללא',
}

MODE_KEYWORDS = (
    (('CYLINDER', 'צילינדר', 'צילימדר'), 'CYLINDER'),
    (('WC', 'תפוס', 'פנוי'), 'WC'),
    (('KEY', 'מפתח'), 'KEY'),
    (('NONE', 'WITHOUT_LOCK', 'ללא'), 'NONE'),
)

LOCK_ALIGNMENT_ERROR = "לא ניתן לקבוע גובה מנעול אוטומטית עבור חלק מהדלתות — נא להגדיר ידנית"


def _has_extra_hinge_customizer(state: ItemRuntimeState, cache: OrderReferenceCache) -> bool:
    family = getattr(state.product, 'product_family', None) if state.product else None
    family_code = str(getattr(family, 'code', '') or '').strip()

    for gc in state.customizers:
        prod_data = cache.customizer_macros.get(gc.customizer_id)
        if prod_data and bool(prod_data.get_param('', 'extra_hinge', family_code=family_code)):
            return True
    return False


def calculate_hardware(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    if not state.spec.has_door:
        state.spec.lock_height = None
        state.spec.hinge_heights = []
        state.spec.hinge_heights_on_frame = []
        return

    _select_lock(state, cache)
    _select_lock_option(state, cache)
    _select_handle(state, cache)
    _select_hinges(state, cache)
    _apply_hardware_substitutes(state, cache)
    _calculate_lock_position(state, cache)
    _calculate_hinge_positions(state, cache)
    _calculate_frame_positions(state)


def align_batch_lock_heights(batch_states: List[ItemRuntimeState]) -> None:
    """Aligns lock heights within the same LockStandardHeight rule across a batch."""
    buckets = collections.defaultdict(list)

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
        if len(bucket) < 2:
            continue
        _process_alignment_bucket(bucket)


def _process_alignment_bucket(bucket: list) -> None:
    bucket.sort(key=lambda pair: (float(pair[0].spec.height or 0), pair[0].spec.item_id))
    rule = bucket[0][1]
    tolerance = float(rule['alignment_tolerance'])
    base_h = float(rule['base_door_height'])
    base_lock = float(rule['base_lock_height'])
    step = float(rule['step'])

    has_conflict = any(
        (float(bucket[i + 1][0].spec.height or 0) - float(bucket[i][0].spec.height or 0)) < tolerance
        and bucket[i + 1][0].spec.lock_height != bucket[i][0].spec.lock_height
        for i in range(len(bucket) - 1)
    )
    if not has_conflict:
        return

    clusters = [[bucket[0][0]]]
    for i in range(1, len(bucket)):
        prev_st = bucket[i - 1][0]
        curr_st = bucket[i][0]
        if (float(curr_st.spec.height or 0) - float(prev_st.spec.height or 0)) < tolerance:
            clusters[-1].append(curr_st)
        else:
            clusters.append([curr_st])

    for cluster in clusters:
        if len(cluster) < 2:
            continue
        target_lock_h = min(float(st.spec.lock_height) for st in cluster)
        k = round((target_lock_h - base_lock) / step)
        threshold_h = base_h + (k * step)

        for st in cluster:
            if float(st.spec.lock_height) == target_lock_h:
                continue
            if abs(float(st.spec.height or 0) - threshold_h) <= tolerance:
                st.spec.lock_height = target_lock_h
                st.spec.lock_height_on_frame = target_lock_h + float(st.spec.leaf_top_clearance or 0)

    for i in range(len(bucket) - 1):
        st1 = bucket[i][0]
        st2 = bucket[i + 1][0]
        if (
                (float(st2.spec.height or 0) - float(st1.spec.height or 0)) < tolerance
                and st1.spec.lock_height != st2.spec.lock_height
        ):
            st1.add_error(LOCK_ALIGNMENT_ERROR)
            st2.add_error(LOCK_ALIGNMENT_ERROR)


def _select_lock(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    spec = state.spec
    for gc in state.find_customizers({'LOCK'}):
        c = gc.customizer
        if c.hardware and c.hardware.role == Hardware.HardwareRole.CYLINDER:
            continue

        # Clear existing lock first; replace only if customizer specifies hardware
        spec.lock_id = None
        spec.lock_name = 'ללא מנעול'
        state.override_lock_height = None
        state.set_bom_hardware_slot('lock', 'מנעול', None, cache)

        if c.hardware:
            spec.lock_id = c.hardware.id
            spec.lock_name = (c.hardware.common_name or '').strip() or c.hardware.name
            state.set_bom_hardware_slot('lock', 'מנעול', c.hardware, cache)

            for i in range(1, 6):
                label = (getattr(c, f'par{i}_label') or '').lower()
                val = getattr(gc, f'par{i}') or getattr(c, f'par{i}_value')
                if ('גובה' in label or 'height' in label) and val not in (None, ''):
                    try:
                        num = float(val)
                        if num != 0:
                            state.override_lock_height = num
                            break
                    except (ValueError, TypeError):
                        pass

    if not spec.lock_id:
        spec.lock_name = 'ללא מנעול'
        state.set_bom_hardware_slot('lock', 'מנעול', None, cache)


def _select_lock_option(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    spec = state.spec
    if not spec.lock_id or spec.lock_name == 'ללא מנעול':
        state.cylinder_hardware_id = None
        spec.lock_option_type = MODE_LABELS['NONE']
        state.lock_mode = 'NONE'
        state.set_bom_hardware_slot('cylinder', 'צילינדר', None, cache)
        return

    curr_lock = cache.hardware_by_id.get(spec.lock_id)
    base_mode = str(curr_lock.get_prop('lock_mode') or '').strip().upper() if curr_lock else ''
    target_mode = base_mode if base_mode in ('WC', 'CYLINDER', 'KEY') else 'WC'
    cylinder_hw: Optional[Hardware] = None

    for gc in state.find_customizers({'LOCK'}):
        c = gc.customizer
        if c.hardware and getattr(c.hardware, 'role', '') == 'CYLINDER':
            cylinder_hw = cache.hardware_by_id.get(c.hardware_id, c.hardware)
            target_mode = 'CYLINDER'
            continue

        raw_val = _extract_option_param(gc)
        if raw_val:
            resolved_cyl = _resolve_cylinder(raw_val, cache)
            if resolved_cyl:
                cylinder_hw = resolved_cyl
                target_mode = 'CYLINDER'
            else:
                target_mode = _parse_mode_text(raw_val, target_mode)

    state.lock_mode = target_mode
    spec.lock_option_type = MODE_LABELS.get(target_mode, MODE_LABELS['WC'])

    state.cylinder_hardware_id = cylinder_hw.id if cylinder_hw else None
    state.set_bom_hardware_slot('cylinder', 'צילינדר', cylinder_hw, cache)

    matched_lock = cache.find_hardware_variant(curr_lock, 'LOCK', target_mode, match_color=False)
    if matched_lock and matched_lock.id != spec.lock_id:
        spec.lock_id = matched_lock.id
        spec.lock_name = (matched_lock.common_name or '').strip() or matched_lock.name
        state.set_bom_hardware_slot('lock', 'מנעול', matched_lock, cache)


def _select_handle(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    spec = state.spec
    lock_hw = cache.hardware_by_id.get(spec.lock_id) if spec.lock_id else None
    raw_has_handle = lock_hw.get_prop('has_handle') if lock_hw else None
    has_handle = bool(lock_hw) and (True if raw_has_handle is None else bool(raw_has_handle))

    spec.has_handle = has_handle
    if not has_handle or not state.order.handle_id:
        spec.handle_name = 'ללא ידית'
        state.handle_hardware_id = None
        state.set_bom_hardware_slot('handle', 'ידיות', None, cache)
        return

    lock_mode = str(
        (lock_hw.get_prop('lock_mode') if lock_hw else '')
        or state.lock_mode
        or ''
    ).strip().upper()

    base_handle = cache.hardware_by_id.get(state.order.handle_id, state.order.handle)
    eff_handle = cache.find_hardware_variant(base_handle, 'HANDLE', lock_mode, match_color=True)
    if not eff_handle:
        spec.handle_name = 'ללא ידית'
        state.handle_hardware_id = None
        state.set_bom_hardware_slot('handle', 'ידיות', None, cache)
        return

    spec.handle_name = eff_handle.name
    state.handle_hardware_id = eff_handle.id
    state.set_bom_hardware_slot('handle', 'ידיות', eff_handle, cache)


def _select_hinges(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    spec = state.spec
    for gc in state.find_customizers({'HINGES'}):
        c = gc.customizer

        # Clear existing hinges first; replace only if customizer specifies hardware
        spec.hinge_name = 'ללא צירים'
        spec.hinge_heights = []
        state.hinge_hardware_id = None
        state.override_hinge_heights = None
        state.set_bom_hardware_slot('hinge', 'צירים', None, cache)

        if c.hardware:
            spec.hinge_name = (c.hardware.common_name or '').strip() or c.hardware.name
            state.hinge_hardware_id = c.hardware.id
            state.set_bom_hardware_slot('hinge', 'צירים', c.hardware, cache)

            custom_heights = []
            for i in range(1, 6):
                val = getattr(gc, f'par{i}') or getattr(c, f'par{i}_value')
                if val not in (None, ''):
                    try:
                        num = float(val)
                        if num > 0:
                            custom_heights.append(num)
                    except (ValueError, TypeError):
                        pass
            if custom_heights:
                state.override_hinge_heights = custom_heights

    if not state.hinge_hardware_id:
        spec.hinge_name = 'ללא צירים'
        spec.hinge_heights = []
        state.set_bom_hardware_slot('hinge', 'צירים', None, cache)


def _calculate_lock_position(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    spec = state.spec
    item = state.item

    if not spec.lock_id or spec.lock_name == 'ללא מנעול':
        spec.lock_height = None
        return

    effective_height = None
    is_manual = False
    rule_meta = None

    if item.custom_lock_height is not None and str(item.custom_lock_height).strip() != '':
        try:
            val = float(item.custom_lock_height)
            if val != 0:
                effective_height = val
                is_manual = True
        except (ValueError, TypeError):
            pass

    if effective_height is None and state.override_lock_height:
        effective_height = float(state.override_lock_height)
        is_manual = True

    if effective_height is None:
        effective_height, rule_meta = _resolve_std_lock_height(state, cache)

    if effective_height is None or effective_height == 0:
        state.add_error(f"לא נמצא גובה תקני למנעול '{spec.lock_name}' (דלת מס' {item.mark or item.id})")
        return

    spec.lock_height = effective_height
    state.lock_alignment_meta = {'is_manual': is_manual, 'rule': rule_meta}


def _resolve_std_lock_height(
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
) -> Tuple[Optional[float], Optional[dict]]:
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


def _calculate_hinge_positions(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    spec = state.spec
    item = state.item

    if not spec.hinge_name or spec.hinge_name in ('N/A', 'ללא צירים', 'ללא'):
        spec.hinge_heights = []
        return

    effective_heights: Optional[List[float]] = None

    has_item_hinges = any(
        getattr(item, f'custom_hinge{i}', None) not in (None, '', 0, '0')
        for i in range(1, 6)
    )
    if has_item_hinges:
        effective_heights = []
        for i in range(1, 6):
            val = getattr(item, f'custom_hinge{i}', None)
            if val not in (None, '', 0, '0'):
                try:
                    num = float(val)
                    if num > 0:
                        effective_heights.append(num)
                except (ValueError, TypeError):
                    pass
    elif isinstance(state.override_hinge_heights, list):
        effective_heights = [float(h) for h in state.override_hinge_heights if float(h) > 0]
    elif state.hinge_hardware_id and state.product and state.product.product_family_id:
        door_h = float(item.height or 0)
        rules = cache.hinge_rules.get((state.product.product_family_id, state.hinge_hardware_id), [])
        matching_rules = [
            r for r in rules
            if float(r.min_height) <= door_h <= float(r.max_height)
        ]

        if matching_rules:
            matching_rules.sort(key=lambda r: (int(r.hinge_count or 0), r.id))
            use_extra = _has_extra_hinge_customizer(state, cache)

            if use_extra:
                min_count = int(matching_rules[0].hinge_count or 0)
                max_rule = matching_rules[-1]
                if len(matching_rules) < 2 or int(max_rule.hinge_count or 0) <= min_count:
                    state.add_error(
                        f"לא נמצא סט צירים מורחב (ציר נוסף) עבור '{spec.hinge_name}' "
                        f"לגובה {door_h:g} (דלת מס' {item.mark or item.id})"
                    )
                    return
                std = max_rule
            else:
                std = matching_rules[0]

            effective_heights = []
            for i in range(1, 6):
                val = getattr(std, f'value{i}', None)
                if val is not None and float(val) > 0:
                    effective_heights.append(float(val))

    if effective_heights is None:
        state.add_error(f"לא נמצאו גבהים תקניים לצירים עבור '{spec.hinge_name}' (דלת מס' {item.mark or item.id})")
        return

    if len(effective_heights) == 1:
        state.add_error(f"נדרשים לפחות 2 צירים לדלת מס' {item.mark or item.id} (הוגדר ציר 1)")
        return

    spec.hinge_heights = effective_heights


def _calculate_frame_positions(state: ItemRuntimeState) -> None:
    spec = state.spec
    top_clearance = float(spec.leaf_top_clearance or 0)

    if spec.lock_height is not None:
        spec.lock_height_on_frame = (
            spec.lock_height if spec.lock_height < 0 else spec.lock_height + top_clearance
        )
    spec.hinge_heights_on_frame = [h + top_clearance for h in spec.hinge_heights]


def _parse_mode_text(raw_val: str, default: str) -> str:
    up_val = raw_val.upper()
    for keywords, mode in MODE_KEYWORDS:
        if any(k in up_val for k in keywords):
            return mode
    return default


def _extract_option_param(gc) -> str:
    c = gc.customizer
    for i in range(1, 6):
        label = (getattr(c, f'par{i}_label') or '').lower()
        if 'גובה' in label or 'height' in label:
            continue
        has_options = bool((getattr(c, f'par{i}_options') or '').strip())
        is_option = has_options or any(k in label for k in ('נעילה', 'סוג', 'צילינדר', 'option', 'type', 'lock'))
        if is_option:
            val = getattr(gc, f'par{i}') or getattr(c, f'par{i}_value')
            if val is not None and str(val).strip():
                return str(val).strip()
    return ''


def _resolve_cylinder(raw_val: str, cache: OrderReferenceCache) -> Optional[Hardware]:
    val = raw_val.strip()
    if not val:
        return None
    if val.upper().startswith('SKU='):
        return cache.hardware_by_sku.get(val.split('=', 1)[1].strip())
    if val.isdigit():
        hw = cache.hardware_by_id.get(int(val))
        return hw if (hw and hw.role == 'CYLINDER') else None
    hw = cache.hardware_by_sku.get(val)
    if hw and hw.role == 'CYLINDER':
        return hw
    return cache.hardware_by_name_role.get((val, 'CYLINDER'))


def _collect_hardware_substitute_conditions(state: ItemRuntimeState) -> List[str]:
    """
    Collects all active condition keys for Hardware.properties['substitutes']:
      - 'outward' for outward opening
      - 'double_door' for double doors
      - all lowercase tags from active group customizers (e.g. 'door_closer')
      - explicit conditions added by plugins via state.add_hardware_substitute_condition(...)
    """
    raw: List[str] = []
    if str(getattr(state.item, 'opening', '') or '').strip().upper() in ('OUT', 'OUTWARD', 'החוצה'):
        raw.append('outward')
    if state.spec.is_double_door:
        raw.append('double_door')

    for gc in state.customizers:
        tag_str = (gc.customizer.tag or '').strip()
        for token in tag_str.replace(',', ' ').split():
            clean = token.strip().lower()
            if clean:
                raw.append(clean)

    for cond in state.hardware_substitute_conditions:
        clean = str(cond or '').strip().lower()
        if clean:
            raw.append(clean)

    return list(dict.fromkeys(raw))


def _resolve_substituted_hw(
        hw: Optional[Hardware],
        conditions: List[str],
        family_code: Optional[str],
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
) -> Optional[Hardware]:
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
    """
    Applies properties['substitutes'] to lock, cylinder, handle, and hinges
    before calculating heights, CNC macros, and warehouse quantities.
    """
    conditions = _collect_hardware_substitute_conditions(state)
    if not conditions:
        return

    spec = state.spec
    family = getattr(state.product, 'product_family', None) if state.product else None
    family_code = getattr(family, 'code', None)

    # 1. Lock
    if spec.lock_id:
        curr_lock = cache.hardware_by_id.get(spec.lock_id)
        sub_lock = _resolve_substituted_hw(curr_lock, conditions, family_code, state, cache)
        if sub_lock and sub_lock.id != spec.lock_id:
            sub_lock = cache.find_hardware_variant(sub_lock, 'LOCK', state.lock_mode, match_color=False)
            spec.lock_id = sub_lock.id
            spec.lock_name = (sub_lock.common_name or '').strip() or sub_lock.name
            state.set_bom_hardware_slot('lock', 'מנעול', sub_lock, cache)
            _select_handle(state, cache)

    # 2. Cylinder
    if state.cylinder_hardware_id:
        curr_cyl = cache.hardware_by_id.get(state.cylinder_hardware_id)
        sub_cyl = _resolve_substituted_hw(curr_cyl, conditions, family_code, state, cache)
        if sub_cyl and sub_cyl.id != state.cylinder_hardware_id:
            state.cylinder_hardware_id = sub_cyl.id
            state.set_bom_hardware_slot('cylinder', 'צילינדר', sub_cyl, cache)

    # 3. Handle
    if state.handle_hardware_id:
        curr_handle = cache.hardware_by_id.get(state.handle_hardware_id)
        sub_handle = _resolve_substituted_hw(curr_handle, conditions, family_code, state, cache)
        if sub_handle and sub_handle.id != state.handle_hardware_id:
            sub_handle = cache.find_hardware_variant(sub_handle, 'HANDLE', state.lock_mode, match_color=True)
            state.handle_hardware_id = sub_handle.id
            spec.handle_name = sub_handle.name
            state.set_bom_hardware_slot('handle', 'ידיות', sub_handle, cache)

    # 4. Hinges (heights for the substituted hinge are resolved later in _calculate_hinge_positions)
    if state.hinge_hardware_id:
        curr_hinge = cache.hardware_by_id.get(state.hinge_hardware_id)
        sub_hinge = _resolve_substituted_hw(curr_hinge, conditions, family_code, state, cache)
        if sub_hinge and sub_hinge.id != state.hinge_hardware_id:
            state.hinge_hardware_id = sub_hinge.id
            spec.hinge_name = (sub_hinge.common_name or '').strip() or sub_hinge.name
            state.set_bom_hardware_slot('hinge', 'צירים', sub_hinge, cache)

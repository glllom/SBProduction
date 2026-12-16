from typing import Any, Dict, List

from apps.engineering.models import CustomizerProductionData, ProductionStation
from apps.orders.models import OrderItemsGroup
from apps.production.models import DoorLabel
from .base import ItemRuntimeState
from ..cache import OrderReferenceCache

_STRUCTURAL_KEYS = {'machines', 'by_family', 'by_param', 'modifiers'}


def _to_float(value: Any) -> float | None:
    if value in (None, ''):
        return None
    try:
        return float(str(value).strip().replace(',', '.'))
    except (ValueError, TypeError):
        return None


def _merge_flat(target: Dict[str, Any], source: Any) -> None:
    if not isinstance(source, dict):
        return
    for key, val in source.items():
        if key not in _STRUCTURAL_KEYS:
            target[key] = val


def _lookup_family_block(container: Any, family_code: str) -> Dict[str, Any] | None:
    if not family_code or not isinstance(container, dict):
        return None
    by_family = container.get('by_family')
    if not isinstance(by_family, dict):
        return None
    if family_code in by_family and isinstance(by_family[family_code], dict):
        return by_family[family_code]
    target_lower = family_code.lower()
    for key, val in by_family.items():
        if str(key).strip().lower() == target_lower and isinstance(val, dict):
            return val
    return None


def _apply_param_overrides(target: Dict[str, Any], container: Any, gc: Any) -> None:
    if not gc or not isinstance(container, dict):
        return
    by_param = container.get('by_param')
    if not isinstance(by_param, dict):
        return
    for i in range(1, 6):
        par_key = f'par{i}'
        par_map = by_param.get(par_key)
        if not isinstance(par_map, dict):
            continue
        raw_val = getattr(gc, par_key, None)
        if raw_val in (None, ''):
            continue
        val_str = str(raw_val).strip()
        candidates = [val_str]
        if val_str.upper().startswith('SKU='):
            candidates.append(val_str[4:].strip())
        for candidate in candidates:
            entry = par_map.get(candidate)
            if isinstance(entry, dict):
                _merge_flat(target, entry)
                break


def _resolve_machine_params(
        macro: CustomizerProductionData,
        machine: str,
        family_code: str,
        gc: Any = None,
) -> Dict[str, Any]:
    """Resolves flat machine settings from macro.params with by_family and by_param overrides."""
    params = macro.params if isinstance(macro.params, dict) else {}
    machines = params.get('machines') if isinstance(params.get('machines'), dict) else {}
    machine_cfg = machines.get(machine) if isinstance(machines.get(machine), dict) else {}

    resolved: Dict[str, Any] = {}

    # 1. Machine-level defaults
    _merge_flat(resolved, machine_cfg)

    # 2. Family overrides (root by_family -> machines.<machine>.by_family)
    root_family = _lookup_family_block(params, family_code)
    if root_family:
        _merge_flat(resolved, root_family)
        fam_machines = root_family.get('machines')
        if isinstance(fam_machines, dict):
            _merge_flat(resolved, fam_machines.get(machine))
    _merge_flat(resolved, _lookup_family_block(machine_cfg, family_code))

    # 3. Parameter overrides (root by_param -> machines.<machine>.by_param)
    _apply_param_overrides(resolved, params, gc)
    _apply_param_overrides(resolved, machine_cfg, gc)

    return resolved


def _resolve_hardware_macro(
        hardware_id: int | None,
        cache: OrderReferenceCache,
) -> CustomizerProductionData | None:
    if not hardware_id:
        return None
    macro = cache.hardware_macros_by_hw_id.get(hardware_id)
    if macro is not None:
        return macro
    hw = cache.hardware_by_id.get(hardware_id)
    hw_cn = (hw.common_name or '').strip() if hw else ''
    if hw and hw_cn:
        for candidate in cache.hardware_macros_by_hw_id.values():
            cand_hw = getattr(candidate.customizer, 'hardware', None)
            if (
                    cand_hw
                    and cand_hw.role == hw.role
                    and (cand_hw.common_name or '').strip() == hw_cn
            ):
                return candidate
    return None


def _needs_alternative_for_finishing(
        state: ItemRuntimeState,
        cache: OrderReferenceCache,
        family_code: str,
) -> bool:
    """Checks CustomizerProductionData.params for ESSEPIGI restrictions (supported / max_lock_height)."""
    entries: List[tuple[CustomizerProductionData, Any]] = []
    seen_macro_ids: set[int] = set()

    # Active group customizers (with gc so by_param overrides apply)
    for gc in state.customizers:
        macro = cache.customizer_macros.get(gc.customizer_id)
        if macro and macro.id not in seen_macro_ids:
            entries.append((macro, gc))
            seen_macro_ids.add(macro.id)

    # Resolved lock and hinge hardware (covers BOM defaults and substituted hardware)
    hinge_id = state.hinge_hardware_id
    if not hinge_id:
        hinge_bi = next(
            (bi for bi in state.spec.bom_items if str(bi.tag or '').lower() == 'hinge'),
            None,
        )
        hinge_id = hinge_bi.item_id if hinge_bi else None

    for hw_id in (state.spec.lock_id, hinge_id):
        macro = _resolve_hardware_macro(hw_id, cache)
        if macro and macro.id not in seen_macro_ids:
            entries.append((macro, None))
            seen_macro_ids.add(macro.id)

    lock_height = _to_float(state.spec.lock_height)
    machine = DoorLabel.TargetMachine.ESSEPIGI

    for macro, gc in entries:
        cfg = _resolve_machine_params(macro, machine, family_code, gc=gc)
        if cfg.get('supported') is False:
            return True
        max_lock_height = _to_float(cfg.get('max_lock_height'))
        if max_lock_height is not None and lock_height is not None and lock_height > max_lock_height:
            return True

    return False


def calculate_routing(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    if state.phase == 'phase1' or not state.group or not state.product:
        return

    spec = state.spec
    group = state.group
    limits = state.rules.cnc_limits

    # 1. Edge shape flag by door family (used by labels and warehouse guillotine rules)
    door_family = getattr(state.product, 'product_family', None)
    family_id = state.product.product_family_id
    family_code = (getattr(door_family, 'code', '') or '').strip()
    perim_obj = cache.perimeter_by_family.get(family_id)
    spec.edge_shape = bool(perim_obj and perim_obj.rebate)

    # 2. Base route stations (VERIFICATION -> product route -> customizer extra stations -> PAINTING)
    base_stations: List[ProductionStation] = []
    seen_ids = set()

    def add_station(st: ProductionStation | None) -> None:
        if st and st.id not in seen_ids:
            base_stations.append(st)
            seen_ids.add(st.id)

    add_station(cache.verification_station)
    for st in cache.route_stations_by_product.get(state.product.id, []):
        add_station(st)

    for gc in state.customizers:
        for rule in cache.customizer_station_rules.get(gc.customizer_id, []):
            if rule.station and rule.station.active and not getattr(rule, 'force_alternative_machine', False):
                add_station(rule.station)

    needs_paint = (
            group.panel_paint_option != OrderItemsGroup.PaintOption.NO_PAINT
            or group.frame_paint_option != OrderItemsGroup.PaintOption.NO_PAINT
    )
    if needs_paint:
        add_station(cache.painting_station)

    # 3. Check Essepigi dimensional limits (in cm, across all leaves and trapezoid widths)
    if spec.panel_dimensions:
        panels_to_check = spec.panel_dimensions
    else:
        panels_to_check = [{
            'width': spec.width,
            'width_bottom': spec.width_bottom,
            'height': spec.height,
        }]

    has_trapezoid_width = any(
        p.get('width_bottom') is not None
        and round(float(p.get('width_bottom') or 0), 2) != round(float(p.get('width') or 0), 2)
        for p in panels_to_check
    )

    fits_essepigi_dims = (not has_trapezoid_width) and all(
        (limits.essepigi_min_w <= max(float(p.get('width') or 0),
                                      float(p.get('width_bottom') or 0)) <= limits.essepigi_max_w)
        and (limits.essepigi_min_h <= float(p.get('height') or 0) <= limits.essepigi_max_h)
        for p in panels_to_check
    )

    forced_alt_finishing = _needs_alternative_for_finishing(state, cache, family_code)

    # 4. Final stations and CNC target machines per label type (0, 1, 2)
    final_stations: List[ProductionStation] = []
    cnc_targets: Dict[int, str] = {}
    roughing_indices = (
        int(DoorLabel.LabelType.PRE_ROUGHING),
        int(DoorLabel.LabelType.ROUGHING),
    )

    for st in base_stations:
        effective_st = st
        if st.is_label:
            is_roughing_station = st.label_type_index in roughing_indices
            if is_roughing_station:
                # Roughing stations (0 and 1) only fall back to Accord due to dimensions.
                needs_alt = not fits_essepigi_dims
            else:
                needs_alt = (
                        (not fits_essepigi_dims)
                        or spec.is_double_door
                        or forced_alt_finishing
                )

            if needs_alt and st.alternative_station_id:
                effective_st = st.alternative_station

            label_idx = effective_st.label_type_index
            if label_idx is not None and effective_st.target_machine:
                cnc_targets[label_idx] = effective_st.target_machine

        final_stations.append(effective_st)

    roughing_default = (
        DoorLabel.TargetMachine.ESSEPIGI
        if fits_essepigi_dims
        else DoorLabel.TargetMachine.ACCORD_STD
    )
    finishing_default = (
        DoorLabel.TargetMachine.ESSEPIGI
        if (fits_essepigi_dims and not spec.is_double_door and not forced_alt_finishing)
        else DoorLabel.TargetMachine.ACCORD_STD
    )

    cnc_targets.setdefault(int(DoorLabel.LabelType.PRE_ROUGHING), roughing_default)
    cnc_targets.setdefault(int(DoorLabel.LabelType.ROUGHING), roughing_default)
    cnc_targets.setdefault(int(DoorLabel.LabelType.FINISHING), finishing_default)

    # 5. Special detail flag switches ONLY label 2 (FINISHING) to ACCORD_CUSTOM
    if spec.is_special_detail:
        cnc_targets[int(DoorLabel.LabelType.FINISHING)] = DoorLabel.TargetMachine.ACCORD_CUSTOM

    spec.route_station_ids = [s.id for s in final_stations if s and s.id]
    spec.route_station_codes = [s.code for s in final_stations if s and s.code]
    spec.cnc_targets = cnc_targets

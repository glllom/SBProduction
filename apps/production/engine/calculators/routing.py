from typing import Dict, List

from apps.engineering.models import ProductionStation
from apps.orders.models import OrderItemsGroup
from apps.production.models import DoorLabel
from .base import ItemRuntimeState
from ..cache import OrderReferenceCache


def calculate_routing(state: ItemRuntimeState, cache: OrderReferenceCache) -> None:
    if state.phase == 'phase1' or not state.group or not state.product:
        return

    spec = state.spec
    group = state.group
    limits = state.rules.cnc_limits

    # 1. Флаг edge_shape по семейству двери (нужен и наклейкам, и складу для гильотин)
    family_id = state.product.product_family_id
    perim_obj = cache.perimeter_by_family.get(family_id)
    spec.edge_shape = bool(perim_obj and perim_obj.rebate)

    # 2. Базовые станции маршрута (VERIFICATION -> маршрут модели -> доп. станции кастомизаторов -> PAINTING)
    base_stations: List[ProductionStation] = []
    seen_ids = set()

    def add_station(st: ProductionStation | None) -> None:
        if st and st.id not in seen_ids:
            base_stations.append(st)
            seen_ids.add(st.id)

    add_station(cache.verification_station)
    for st in cache.route_stations_by_product.get(state.product.id, []):
        add_station(st)

    forced_station_ids = set()
    for gc in state.customizers:
        for rule in cache.customizer_station_rules.get(gc.customizer_id, []):
            if rule.force_alternative_machine:
                forced_station_ids.add(rule.station_id)
            elif rule.station and rule.station.active:
                add_station(rule.station)

    needs_paint = (
            group.panel_paint_option != OrderItemsGroup.PaintOption.NO_PAINT
            or group.frame_paint_option != OrderItemsGroup.PaintOption.NO_PAINT
    )
    if needs_paint:
        add_station(cache.painting_station)

    # 3. Проверка габаритных лимитов Essepigi (в см, с учётом всех полотен и трапеции)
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

    forced_alt_finishing = bool(forced_station_ids)

    # 4. Итоговый список станций и целевых станков ЧПУ по типу наклейки (0, 1, 2)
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
                # Для обгонок (0 и 1) единственная причина ухода на Accord — габариты
                needs_alt = not fits_essepigi_dims
            else:
                needs_alt = (
                        (not fits_essepigi_dims)
                        or spec.is_double_door
                        or forced_alt_finishing
                        or (st.id in forced_station_ids)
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

    # 5. Флаг פרט מיוחד: переводит ТОЛЬКО наклейку 2 (FINISHING) в режим ACCORD_CUSTOM
    if spec.is_special_detail:
        cnc_targets[int(DoorLabel.LabelType.FINISHING)] = DoorLabel.TargetMachine.ACCORD_CUSTOM

    spec.route_station_ids = [s.id for s in final_stations if s and s.id]
    spec.route_station_codes = [s.code for s in final_stations if s and s.code]
    spec.cnc_targets = cnc_targets

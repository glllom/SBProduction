"""
Однопроходный генератор производственных наклеек BarTender / CNC (DoorLabelGenerator).

Назначение модуля:
    Заменяет старый многоэтапный DoorLabelService (label_services.py), который 4 раза
    мутировал черновики наклеек в разных точках пайплайна и плодил N+1 запросы к БД.

Принципы работы:
    1. Запускается ОДИН раз в конце OrderSpecEngine.execute() — уже ПОСЛЕ того как
       рассчитаны геометрия, BOM, фурнитура, маршрутизация и выполнено выравнивание
       высот замков внутри батча (align_batch_lock_heights).
    2. Использует исключительно предзагруженный OrderReferenceCache (0 запросов к БД
       при построении черновиков; запись в БД — 1 транзакция bulk_update / bulk_create).
    3. Единственное место в проекте, где сантиметры переводятся в миллиметры (см * 10 -> мм)
       для QR-кодов Essepigi / Accord.
    4. Правило פרט מיוחד (is_special_detail): целевая машина ACCORD_CUSTOM выставляется
       в calculators/routing.py ТОЛЬКО для наклейки 2 (FINISHING), а генератор формирует
       для неё путь проекта C:\\Ww8\\PROJECTS\\{order_num}\\d{mark}.pgmx.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from django.db import transaction

from apps.catalog.models import Hardware, MachiningFeature
from apps.engineering.models import HardwareMacroFile, PerimeterRoutingFile
from apps.orders.models import Order, OrderItemsGroup
from apps.production.cnc import MachineContext, MachineRegistry
from apps.production.engine.cache import OrderReferenceCache
from apps.production.engine.calculators.base import ItemRuntimeState
from apps.production.models import DoorLabel

# Теги материалов в SpecBOMItem, которые нужно игнорировать при сборе MachiningFeature фурнитуры
_MATERIAL_BOM_TAGS = frozenset({
    'frame', 'covering', 'base', 'filling', 'panel_frame', 'edge',
    'casing', 'door_casing', 'profile1', 'profile2', 'profile3',
    'other1', 'other2', 'other3', 'other4', 'other5', 'wood_edge',
})

# Список полей DoorLabel, обновляемых при пересчёте (счётчики print_count и last_printed_at сохраняются!)
_LABEL_UPDATE_FIELDS = [
    'order_number', 'client_name', 'completion_date',
    'item_mark', 'total_items',
    'product_family_name', 'product_family_code',
    'width', 'width_bottom', 'height', 'direction', 'edge_type', 'edge_sides',
    'is_paint', 'is_special_detail',
    'lock_name', 'lock_height',
    'hinge_name', 'hinges_str',
    'addons_summary', 'comment',
    'target_machine', 'qr_payload', 'front_program_code',
]


class DoorLabelGenerator:
    """
    Генератор и синхронизатор таблицы DoorLabel для заказа.

    Жизненный цикл:
        1. build_drafts_for_order(...) — чистый расчёт в памяти (0 SQL-запросов).
           Попутно проверяет конфликты и отсутствие HardwareMacroFile по MachiningFeature
           и добавляет ошибки в state.spec.errors (чтобы их ловил и dry-run валидатор).
        2. persist_drafts(...) — пакетно обновляет/создаёт записи в DoorLabel
           с сохранением истории печати (print_count / last_printed_at) и удалением
           устаревших наклеек только для пересчитанных позиций.
    """

    @classmethod
    def build_drafts_for_order(
            cls,
            order: Order,
            states_by_batch: Dict[str, List[ItemRuntimeState]],
            cache: OrderReferenceCache,
    ) -> List[Dict[str, Any]]:
        """
        Формирует плоский список словарей-черновиков DoorLabel для всех дверных позиций заказа.
        Выполняется без обращений к БД (только по OrderReferenceCache).
        """
        all_drafts: List[Dict[str, Any]] = []
        for batch_states in states_by_batch.values():
            for state in batch_states:
                if not state.spec.has_door:
                    continue
                all_drafts.extend(cls._build_drafts_for_state(order, state, cache))

        total_doors = len({d['order_item_id'] for d in all_drafts})
        for draft in all_drafts:
            draft['total_items'] = total_doors

        return all_drafts

    @classmethod
    @transaction.atomic
    def persist_drafts(cls, order: Order, all_drafts: List[Dict[str, Any]]) -> None:
        """
        Синхронизирует таблицу DoorLabel для пересчитанных позиций заказа:
            - совпадающие (order_item_id, leaf_role, label_type) обновляются с сохранением print_count;
            - новые создаются через bulk_create;
            - устаревшие наклейки для ТЕХ ЖЕ order_item_id (например, дверь стала одинарной
              или убрали скрытый кант) удаляются; наклейки других батчей не затрагиваются.
        """
        if not all_drafts:
            return

        processed_item_ids = {d['order_item_id'] for d in all_drafts}
        existing_map = {
            (lbl.order_item_id, lbl.leaf_role, lbl.label_type): lbl
            for lbl in DoorLabel.objects.filter(
                order_id=order.id,
                order_item_id__in=processed_item_ids,
            )
        }

        active_keys = set()
        to_create: List[DoorLabel] = []
        to_update: List[DoorLabel] = []

        for draft in all_drafts:
            key = (draft['order_item_id'], draft['leaf_role'], draft['label_type'])
            active_keys.add(key)

            if key in existing_map:
                lbl = existing_map[key]
                for field_name in _LABEL_UPDATE_FIELDS:
                    if field_name in draft:
                        setattr(lbl, field_name, draft[field_name])
                to_update.append(lbl)
            else:
                to_create.append(DoorLabel(**draft))

        # Удаляем осиротевшие наклейки для пересчитанных дверей (например, сменилась роль створки)
        obsolete_ids = [
            lbl.id for key, lbl in existing_map.items()
            if key not in active_keys
        ]
        if obsolete_ids:
            DoorLabel.objects.filter(id__in=obsolete_ids).delete()

        if to_update:
            DoorLabel.objects.bulk_update(to_update, _LABEL_UPDATE_FIELDS)
        if to_create:
            DoorLabel.objects.bulk_create(to_create)

    @classmethod
    def _build_drafts_for_state(
            cls,
            order: Order,
            state: ItemRuntimeState,
            cache: OrderReferenceCache,
    ) -> List[Dict[str, Any]]:
        """Строит комплект наклеек (1-2 створки × 2-3 типа) для одной двери."""
        spec = state.spec
        item = state.item
        group = state.group
        product = state.product
        door_family = getattr(product, 'product_family', None) if product else None
        family_id = getattr(product, 'product_family_id', None) if product else None
        front = (getattr(group, 'front', None) or getattr(order, 'front', None)) if group else None

        # 1. Определяем роли створок и набор типов наклеек
        roles = (
            [DoorLabel.LeafRole.ACTIVE, DoorLabel.LeafRole.PASSIVE]
            if spec.is_double_door
            else [DoorLabel.LeafRole.SINGLE]
        )
        label_types = [
            DoorLabel.LabelType.ROUGHING,
            DoorLabel.LabelType.FINISHING,
        ]
        if spec.is_hidden_wood_edge:
            label_types.insert(0, DoorLabel.LabelType.PRE_ROUGHING)

        # 2. Геометрия полотен (напрямую из spec, без вычислений)
        panels = spec.panel_dimensions or []
        finish_type = str(
            getattr(front, 'finish_type', '')
            or getattr(spec, 'finish_type', '')
            or ''
        ).strip().upper()
        is_paint = bool(
            group
            and group.panel_paint_option != OrderItemsGroup.PaintOption.NO_PAINT
            and finish_type not in ('FORMICA', 'NO_PAINT')
        )

        # 3. Валидация макросов и подписи замка/петель с учётом MachiningFeature
        hinge_id = state.hinge_hardware_id
        if not hinge_id:
            hinge_bi = next((bi for bi in spec.bom_items if str(bi.tag or '').lower() == 'hinge'), None)
            hinge_id = hinge_bi.item_id if hinge_bi else None

        features_by_role = cls._collect_active_machining_features(state, cache, hinge_id=hinge_id)

        lock_macro, lock_err = cls._resolve_hardware_macro(
            hardware_id=spec.lock_id,
            door_family=door_family,
            target_role=Hardware.HardwareRole.LOCK,
            features_by_role=features_by_role,
            cache=cache,
        )
        hinge_macro, hinge_err = cls._resolve_hardware_macro(
            hardware_id=hinge_id,
            door_family=door_family,
            target_role=Hardware.HardwareRole.HINGE,
            features_by_role=features_by_role,
            cache=cache,
        )

        # Активная ручка двери (с учётом возможной замены в spec / BOM, иначе ручка заказа)
        handle_id = None
        if spec.has_handle:
            handle_id = getattr(spec, 'handle_id', None)
            if not handle_id:
                handle_bi = next(
                    (bi for bi in spec.bom_items if str(bi.tag or '').lower() == 'handle'),
                    None,
                )
                handle_id = handle_bi.item_id if handle_bi else None
            if not handle_id:
                handle_id = state.order.handle_id

        handle_macro = None
        if handle_id and door_family:
            handle_candidates = (
                    cache.hardware_macros.get((handle_id, door_family.id))
                    or cache.hardware_macros.get((handle_id, None))
                    or []
            )
            handle_macro = next(
                (m for m in handle_candidates if m.machining_feature_id is None),
                handle_candidates[0] if handle_candidates else None,
            )

        for err_msg in (lock_err, hinge_err):
            if err_msg:
                state.add_error(err_msg)

        lock_label = cls._format_hardware_label(spec.lock_name, lock_macro)
        hinge_label = cls._format_hardware_label(spec.hinge_name, hinge_macro)

        # 4. Объект макроса фасада, текстовая сводка кастомизаторов и высоты петель
        front_macro_obj = (
            getattr(cache, 'front_engraving_files', {}).get(front.id)
            if front else None
        )
        fallback_front_code = cache.front_engravings.get(front.id, "") if front else ""
        addons_summary = cls._build_addons_summary(spec)
        hinges_str = " / ".join(
            f"{float(h):g}"
            for h in (spec.hinge_heights or [])[:5]
            if h not in (None, "", 0)
        )

        engraving_data = spec.engraving_data or {}
        cnc_targets = spec.cnc_targets or {}

        # Подпись канта и количество сторон для наклейки
        edge_label = (spec.edge_label or spec.edge_name or spec.wood_edge_type or '')[:64]
        edge_sides = (
            spec.edge_sides
            if spec.edge_sides is not None
            else (spec.wood_edge_sides if spec.has_wood_edge else None)
        )

        base_mark = str(item.mark or item.id).strip()
        client_name = order.customer or ''
        comment = spec.comment or item.comment or ''
        base_direction = spec.direction or (item.get_direction_display() if item.direction else '') or ''
        is_special_detail = bool(
            getattr(spec, 'is_special_detail', False)
            or getattr(item, 'is_special_detail', False)
        )
        family_name = (getattr(door_family, 'name', '') or '')[:128]
        family_code = (getattr(door_family, 'code', '') or '')[:128]

        drafts: List[Dict[str, Any]] = []
        for role in roles:
            panel = (
                panels[1]
                if (role == DoorLabel.LeafRole.PASSIVE and len(panels) > 1)
                else (panels[0] if panels else {})
            )
            leaf_w = panel.get('width', spec.width)
            leaf_w_bottom = panel.get('width_bottom')
            leaf_h = panel.get('height', spec.height)

            leaf_mark = cls._format_leaf_item_mark(base_mark, role)
            leaf_direction = (
                cls._invert_direction_label(base_direction)
                if role == DoorLabel.LeafRole.PASSIVE
                else base_direction
            )

            for l_type in label_types:
                target_machine = (
                        cnc_targets.get(int(l_type))
                        or cnc_targets.get(str(int(l_type)))
                        or DoorLabel.TargetMachine.ACCORD_STD
                )
                cnc_program, rebate, perimeter_macro = cls._resolve_perimeter_routing(
                    label_type=l_type,
                    family_id=family_id,
                    leaf_role=role,
                    cache=cache,
                    machine=target_machine,
                    family_code=family_code,
                )
                front_program_code = (
                    front_macro_obj.get_macro_name(target_machine, family_code=family_code)
                    if front_macro_obj else fallback_front_code
                )
                effective_rebate = bool(
                    rebate
                    or getattr(spec, 'rebate', False)
                    or getattr(spec, 'edge_shape', False)
                )

                disp_w, disp_w_bottom, disp_h = cls._resolve_display_dimensions(
                    label_type=l_type,
                    leaf_w=leaf_w,
                    leaf_w_bottom=leaf_w_bottom,
                    leaf_h=leaf_h,
                    spec=spec,
                )

                draft: Dict[str, Any] = {
                    'order_id': order.id,
                    'order_item_id': item.id,
                    'order_number': order.order_number,
                    'client_name': client_name,
                    'completion_date': order.completion_date,
                    'item_mark': leaf_mark,
                    'leaf_role': role,
                    'label_type': l_type,
                    'product_family_name': family_name,
                    'product_family_code': family_code,
                    'width': disp_w,
                    'width_bottom': disp_w_bottom,
                    'height': disp_h,
                    'direction': leaf_direction,
                    'edge_type': edge_label,
                    'edge_sides': edge_sides,
                    'is_paint': is_paint,
                    'is_special_detail': is_special_detail,
                    'lock_name': lock_label,
                    'lock_height': spec.lock_height,
                    'hinge_name': hinge_label,
                    'hinges_str': hinges_str,
                    'addons_summary': addons_summary,
                    'comment': comment,
                    'target_machine': target_machine,
                    'front_program_code': front_program_code,
                }
                driver = MachineRegistry.get(target_machine)
                ctx = cls._build_machine_context(
                    label_type=l_type,
                    draft=draft,
                    spec=spec,
                    engraving_data=engraving_data,
                    cnc_program=cnc_program,
                    rebate=effective_rebate,
                    macros={
                        'handle': handle_macro,
                        'lock': lock_macro,
                        'hinge': hinge_macro,
                        'front': front_macro_obj,
                        'perimeter': perimeter_macro,
                    },
                    state=state,
                    cache=cache,
                    base_width_cm=leaf_w,
                    base_width_bottom_cm=leaf_w_bottom,
                    base_height_cm=leaf_h,
                )
                lock_label_suffixes = driver.resolve_lock_label_suffixes(ctx, family_code=family_code)
                if lock_label_suffixes:
                    base_lock_text = (draft['lock_name'] or '').strip()
                    suffix_text = " ".join(lock_label_suffixes)
                    draft['lock_name'] = (
                        f"{base_lock_text} {suffix_text}" if base_lock_text else suffix_text
                    )[:128]

                draft['qr_payload'] = driver.build_qr_payload(ctx)
                drafts.append(draft)

        return drafts

    @staticmethod
    def _resolve_display_dimensions(
            label_type: int,
            leaf_w: Optional[float],
            leaf_w_bottom: Optional[float],
            leaf_h: Optional[float],
            spec,
    ) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        """
        Возвращает (width, width_bottom, height) в см для отображения на наклейке:
          - Наклейка 0 (PRE_ROUGHING): минус кант по активным сторонам;
          - Наклейка 1 (ROUGHING): минус кант для нескрытого канта, для скрытого — полный размер;
          - Наклейка 2 (FINISHING): полный конечный размер полотна.
        Флаг has_rebate здесь не учитывается (он относится только к QR-коду станка).
        """
        if label_type == DoorLabel.LabelType.FINISHING:
            return leaf_w, leaf_w_bottom, leaf_h

        is_hidden_edge = bool(getattr(spec, 'is_hidden_wood_edge', False))
        if label_type == DoorLabel.LabelType.ROUGHING and is_hidden_edge:
            return leaf_w, leaf_w_bottom, leaf_h

        edge_t_cm = float(
            getattr(spec, 'edge_thickness', 0)
            or getattr(spec, 'wood_edge_thickness', 0)
            or 0
        )
        if edge_t_cm <= 0:
            return leaf_w, leaf_w_bottom, leaf_h

        raw_sides = getattr(spec, 'edge_sides', None)
        if raw_sides is None:
            raw_sides = getattr(spec, 'wood_edge_sides', 4) if getattr(spec, 'has_wood_edge', False) else 4
        edge_sides = int(raw_sides or 0)
        has_wood_edge = bool(getattr(spec, 'has_wood_edge', False))

        edge_adj_h = round(0.3 * max(0, 4 - edge_sides), 2) if has_wood_edge else 0.0
        deduct_w = round(edge_t_cm * 2.0, 2)
        deduct_h = round(edge_t_cm * max(0, edge_sides - 2) - edge_adj_h, 2)

        disp_w = round(float(leaf_w) - deduct_w, 2) if leaf_w is not None else None
        disp_w_bottom = round(float(leaf_w_bottom) - deduct_w, 2) if leaf_w_bottom is not None else None
        disp_h = round(float(leaf_h) - deduct_h, 2) if leaf_h is not None else None
        return disp_w, disp_w_bottom, disp_h

    @staticmethod
    def _cm_to_mm(val: float) -> float:
        """Единственная точка перевода линейных габаритов полотна из см в мм для ЧПУ."""
        if val <= 0:
            return 0.0
        return round(val * 10.0, 2)

    @classmethod
    def _resolve_perimeter_routing(
            cls,
            label_type: int,
            family_id: Optional[int],
            leaf_role: int,
            cache: OrderReferenceCache,
            machine: str = '',
            family_code: str = '',
    ) -> Tuple[str, bool, Optional[PerimeterRoutingFile]]:
        """Подбирает имя файла периметральной обработки, флаг rebate и объект PerimeterRoutingFile."""
        routing_obj: Optional[PerimeterRoutingFile] = None

        if label_type == DoorLabel.LabelType.PRE_ROUGHING:
            routing_obj = cache.perimeter_pre_roughing
        elif label_type == DoorLabel.LabelType.ROUGHING and family_id:
            routing_obj = cache.perimeter_by_family.get(family_id)

        if not routing_obj:
            return '', False, None

        raw_filename = routing_obj.get_macro_name(machine, family_code=family_code)
        rebate = bool(routing_obj.rebate)
        if not raw_filename:
            return '', rebate, routing_obj

        # Для двустворчатых дверей добавляем суффикс _dbl1 / _dbl2 к имени программы
        if leaf_role == DoorLabel.LeafRole.ACTIVE:
            suffix = '_dbl1'
        elif leaf_role == DoorLabel.LeafRole.PASSIVE:
            suffix = '_dbl2'
        else:
            suffix = ''

        if suffix:
            name, ext = os.path.splitext(raw_filename)
            return (f"{name}{suffix}{ext}" if ext else f"{name}{suffix}"), rebate, routing_obj

        return raw_filename, rebate, routing_obj

    @classmethod
    def _build_machine_context(
            cls,
            label_type: int,
            draft: Dict[str, Any],
            spec,
            engraving_data: Dict[str, Any],
            cnc_program: str = '',
            rebate: bool = False,
            macros: Optional[Dict[str, Any]] = None,
            state: Any = None,
            cache: Any = None,
            base_width_cm: Optional[float] = None,
            base_width_bottom_cm: Optional[float] = None,
            base_height_cm: Optional[float] = None,
    ) -> MachineContext:
        raw_thickness = float(spec.leaf_thickness or 0)
        thickness_mm = (
            cls._cm_to_mm(raw_thickness)
            if 0 < raw_thickness < 15
            else (raw_thickness or 40.0)
        )
        qr_w_cm = base_width_cm if base_width_cm is not None else (draft.get('width') or spec.width or 0)
        qr_h_cm = base_height_cm if base_height_cm is not None else (draft.get('height') or spec.height or 0)

        qr_w_bottom_cm = (
            base_width_bottom_cm
            if base_width_bottom_cm is not None
            else (draft.get('width_bottom') or getattr(spec, 'width_bottom', None))
        )
        width_bottom_mm = (
            cls._cm_to_mm(float(qr_w_bottom_cm))
            if qr_w_bottom_cm is not None
            else None
        )

        return MachineContext(
            order_number=str(draft.get('order_number') or ''),
            item_mark=str(draft.get('item_mark') or '1'),
            label_type=int(label_type),
            leaf_role=int(draft.get('leaf_role', DoorLabel.LeafRole.SINGLE)),
            width_mm=cls._cm_to_mm(float(qr_w_cm)),
            width_bottom_mm=width_bottom_mm,
            height_mm=cls._cm_to_mm(float(qr_h_cm)),
            thickness_mm=thickness_mm,
            edge_type=str(draft.get('edge_type') or spec.wood_edge_type or 'STANDARD'),
            rebate=rebate,
            cnc_program=cnc_program,
            lock_height=spec.lock_height,
            hinge_heights=list(spec.hinge_heights or []),
            engraving_data=engraving_data or {},
            spec=spec,
            draft=draft,
            macros=macros or {},
            state=state,
            cache=cache,
        )

    @staticmethod
    def _collect_active_machining_features(
            state: ItemRuntimeState,
            cache: OrderReferenceCache,
            hinge_id: Optional[int],
    ) -> Dict[str, List[MachiningFeature]]:
        """
        Собирает активные MachiningFeature со всей фурнитуры двери (ручка, замок, петли,
        фурнитура кастомизаторов и SpecBOMItem) из OrderReferenceCache без запросов к БД.
        """
        spec = state.spec
        features_by_role: Dict[str, Dict[int, MachiningFeature]] = {}

        def _register_hw(hw: Optional[Hardware]) -> None:
            if not hw:
                return
            feat = getattr(hw, 'machining_feature', None)
            if feat:
                features_by_role.setdefault(feat.affects_role, {})[feat.id] = feat

        # 1. Ручка заказа (только если на двери действительно есть ручка)
        if spec.has_handle and state.order.handle_id:
            _register_hw(cache.hardware_by_id.get(state.order.handle_id))

        # 2. Замок и петли
        if spec.lock_id:
            _register_hw(cache.hardware_by_id.get(spec.lock_id))
        if hinge_id:
            _register_hw(cache.hardware_by_id.get(hinge_id))

        # 3. Фурнитура и SKU-параметры кастомизаторов
        for gc in state.customizers:
            if gc.customizer.hardware_id:
                _register_hw(cache.hardware_by_id.get(gc.customizer.hardware_id))
            for i in range(1, 6):
                raw_val = getattr(gc, f'par{i}', None)
                if isinstance(raw_val, str) and raw_val.strip().upper().startswith('SKU='):
                    sku = raw_val.strip().split('=', 1)[1].strip()
                    if sku:
                        _register_hw(cache.hardware_by_sku.get(sku))

        # 4. Вся остальная фурнитура из итогового BOM (по item_id и sku)
        for bi in spec.bom_items:
            if bi.type != 'hardware' or str(bi.tag or '').lower() in _MATERIAL_BOM_TAGS:
                continue
            if bi.item_id and bi.item_id in cache.hardware_by_id:
                _register_hw(cache.hardware_by_id[bi.item_id])
            elif bi.sku and bi.sku in cache.hardware_by_sku:
                _register_hw(cache.hardware_by_sku[bi.sku])

        return {role: list(bucket.values()) for role, bucket in features_by_role.items()}

    @staticmethod
    def _resolve_hardware_macro(
            hardware_id: Optional[int],
            door_family,
            target_role: str,
            features_by_role: Dict[str, List[MachiningFeature]],
            cache: OrderReferenceCache,
    ) -> Tuple[Optional[HardwareMacroFile], Optional[str]]:
        """
        Подбирает HardwareMacroFile из кэша с учётом MachiningFeature.
        Возвращает (macro_obj, error_message).
        """
        if not hardware_id or not door_family:
            return None, None

        role_features = features_by_role.get(target_role, [])
        if len(role_features) > 1:
            names = ", ".join(f.name for f in role_features)
            return None, f"התנגשות מאפייני עיבוד עבור {target_role}: {names}"

        family_candidates = cache.hardware_macros.get((hardware_id, door_family.id), [])
        global_candidates = cache.hardware_macros.get((hardware_id, None), [])

        if len(role_features) == 1:
            feature = role_features[0]
            macro = (
                    next((m for m in family_candidates if m.machining_feature_id == feature.id), None)
                    or next((m for m in global_candidates if m.machining_feature_id == feature.id), None)
            )
            if not macro or not macro.file_name:
                return None, f"חסר קובץ מאקרו עבור '{feature.name}' למשפחת '{door_family.name}'"
            return macro, None

        macro = (
                next((m for m in family_candidates if m.machining_feature_id is None), None)
                or next((m for m in global_candidates if m.machining_feature_id is None), None)
        )
        return macro, None

    @staticmethod
    def _format_hardware_label(base_name: str, macro: Optional[HardwareMacroFile]) -> str:
        """Формирует понятное оператору название замка/петель для печати на наклейке."""
        if macro and macro.label_name and macro.label_name.strip():
            return macro.label_name.strip()[:128]
        if macro and macro.machining_feature_id:
            feat_name = macro.machining_feature.name
            text = f"{base_name} — {feat_name}" if base_name else feat_name
            return text[:128]
        return (base_name or '')[:128]

    @staticmethod
    def _build_addons_summary(spec) -> str:
        """Собирает текстовую сводку доп. кастомизаторов наклейки (разделитель ' | ')."""
        parts: List[str] = []
        for c in spec.label_customizers or []:
            p_strs = [f"{p.label}:{p.value}" for p in (c.params or [])]
            if p_strs:
                parts.append(f"{c.name} ({', '.join(p_strs)})")
            elif c.name:
                parts.append(c.name)
        return " | ".join(parts)

    @staticmethod
    def _invert_direction_label(direction: str) -> str:
        """Инвертирует направление открывания для пассивной створки (R<->L, ימין<->שמאל)."""
        raw = str(direction or '').strip()
        if not raw:
            return ''
        upper = raw.upper()
        if upper == 'L':
            return 'R'
        if upper == 'R':
            return 'L'
        if upper == 'LEFT':
            return 'RIGHT'
        if upper == 'RIGHT':
            return 'LEFT'
        if 'ימין' in raw:
            return raw.replace('ימין', 'שמאל')
        if 'שמאל' in raw:
            return raw.replace('שמאל', 'ימין')
        return raw

    @staticmethod
    def _format_leaf_item_mark(base_mark: str, leaf_role: int) -> str:
        """Для двустворчатых дверей добавляет פ (активная) или ק (пассивная)."""
        if leaf_role == DoorLabel.LeafRole.ACTIVE:
            return f"{base_mark}פ"
        if leaf_role == DoorLabel.LeafRole.PASSIVE:
            return f"{base_mark}ק"
        return base_mark

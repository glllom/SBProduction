"""
Single-pass BarTender / CNC production label generator (DoorLabelGenerator).

Principles:
    1. Runs once at the end of OrderSpecEngine.execute(), after geometry, BOM,
       hardware, routing, and batch lock-height alignment are finalized.
    2. Uses preloaded OrderReferenceCache exclusively (0 DB queries during draft
       building; DB sync runs in one transaction via bulk_update / bulk_create).
    3. Single place where linear dimensions are converted from cm to mm for CNC QR payloads.
"""

from __future__ import annotations

import os
from typing import Any

from django.db import transaction

from apps.engineering.models import CustomizerProductionData, PerimeterProductionData
from apps.orders.models import Order, OrderItemsGroup
from apps.production.cnc import MachineContext, MachineRegistry
from apps.production.engine.cache import OrderReferenceCache
from apps.production.engine.calculators.base import ItemRuntimeState
from apps.production.models import DoorLabel

# DoorLabel fields updated on recalculation (print_count and last_printed_at are preserved).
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
    Generator and synchronizer for the DoorLabel table.

    Lifecycle:
        1. build_drafts_for_order(...) - pure in-memory calculation (0 SQL queries).
        2. persist_drafts(...) - batch updates/creates DoorLabel rows while preserving
           print history and removing obsolete labels only for recalculated items.
    """

    @classmethod
    def build_drafts_for_order(
            cls,
            order: Order,
            states_by_batch: dict[str, list[ItemRuntimeState]],
            cache: OrderReferenceCache,
    ) -> list[dict[str, Any]]:
        """Builds a flat list of DoorLabel draft dicts for all door items in the order."""
        all_drafts: list[dict[str, Any]] = []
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
    def persist_drafts(cls, order: Order, all_drafts: list[dict[str, Any]]) -> None:
        """
        Synchronizes DoorLabel rows for recalculated order items:
            - matching (order_item_id, leaf_role, label_type) rows are updated keeping print_count;
            - new rows are inserted via bulk_create;
            - obsolete labels for the same order_item_id are deleted; other batches stay untouched.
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

        active_keys: set[tuple[int, int, int]] = set()
        to_create: list[DoorLabel] = []
        to_update: list[DoorLabel] = []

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

        # Remove orphaned labels for recalculated items (e.g. leaf role changed).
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
    ) -> list[dict[str, Any]]:
        """Builds the label set (1-2 leaves x 2-3 label types) for a single door."""
        spec = state.spec
        item = state.item
        group = state.group
        product = state.product
        door_family = getattr(product, 'product_family', None) if product else None
        family_id = getattr(product, 'product_family_id', None) if product else None
        front = (getattr(group, 'front', None) or getattr(order, 'front', None)) if group else None

        # 1. Determine leaf roles and label types.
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

        # 2. Panel geometry and paint flag.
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

        # 3. Resolve lock/hinge macros and active handle hardware.
        hinge_id = state.hinge_hardware_id
        if not hinge_id:
            hinge_bi = next((bi for bi in spec.bom_items if str(bi.tag or '').lower() == 'hinge'), None)
            hinge_id = hinge_bi.item_id if hinge_bi else None

        lock_macro = cls._resolve_hardware_macro(spec.lock_id, state, cache)
        hinge_macro = cls._resolve_hardware_macro(hinge_id, state, cache)

        handle_hw = None
        if spec.has_handle:
            handle_id = getattr(state, 'handle_hardware_id', None) or getattr(spec, 'handle_id', None)
            if not handle_id:
                handle_bi = next(
                    (bi for bi in spec.bom_items if str(bi.tag or '').lower() == 'handle'),
                    None,
                )
                handle_id = handle_bi.item_id if handle_bi else None
            if not handle_id:
                handle_id = state.order.handle_id
            if handle_id:
                handle_hw = cache.hardware_by_id.get(handle_id)

        lock_label = cls._format_hardware_label(spec.lock_name, lock_macro)
        hinge_label = cls._format_hardware_label(spec.hinge_name, hinge_macro)

        # 4. Front engraving macro, customizer summary, and hinge heights string.
        front_macro_obj = cache.front_engraving_files.get(front.id) if front else None
        fallback_front_code = cache.front_engravings.get(front.id, '') if front else ''
        addons_summary = cls._build_addons_summary(spec)
        hinges_str = ' / '.join(
            f'{float(h):g}'
            for h in (spec.hinge_heights or [])[:5]
            if h not in (None, '', 0)
        )

        engraving_data = spec.engraving_data or {}
        cnc_targets = spec.cnc_targets or {}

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

        drafts: list[dict[str, Any]] = []
        for role in roles:
            panel = (
                panels[1]
                if (role == DoorLabel.LeafRole.PASSIVE and len(panels) > 1)
                else (panels[0] if panels else {})
            )
            leaf_w = panel.get('width', spec.width)
            leaf_w_bottom = panel.get('width_bottom')
            leaf_h = panel.get('height', spec.height)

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

                draft: dict[str, Any] = {
                    'order_id': order.id,
                    'order_item_id': item.id,
                    'order_number': order.order_number,
                    'client_name': client_name,
                    'completion_date': order.completion_date,
                    'item_mark': base_mark,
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
                        'handle': handle_hw,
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
                    suffix_text = ' '.join(lock_label_suffixes)
                    draft['lock_name'] = (
                        f'{base_lock_text} {suffix_text}' if base_lock_text else suffix_text
                    )[:128]

                draft['qr_payload'] = driver.build_qr_payload(ctx)
                drafts.append(draft)

        return drafts

    @staticmethod
    def _resolve_display_dimensions(
            label_type: int,
            leaf_w: float | None,
            leaf_w_bottom: float | None,
            leaf_h: float | None,
            spec: Any,
    ) -> tuple[float | None, float | None, float | None]:
        """
        Returns (width, width_bottom, height) in cm for label display:
          - Label 0 (PRE_ROUGHING): minus edge thickness on active sides;
          - Label 1 (ROUGHING): minus edge thickness for non-hidden edge, full size for hidden edge;
          - Label 2 (FINISHING): final leaf dimensions.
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
        """Converts linear leaf dimensions from cm to mm for CNC."""
        if val <= 0:
            return 0.0
        return round(val * 10.0, 2)

    @classmethod
    def _resolve_perimeter_routing(
            cls,
            label_type: int,
            family_id: int | None,
            leaf_role: int,
            cache: OrderReferenceCache,
            machine: str = '',
            family_code: str = '',
    ) -> tuple[str, bool, PerimeterProductionData | None]:
        """Selects perimeter routing filename, rebate flag, and PerimeterProductionData object."""
        routing_obj: PerimeterProductionData | None = None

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

        # Append _dbl1 / _dbl2 suffix for double doors.
        if leaf_role == DoorLabel.LeafRole.ACTIVE:
            suffix = '_dbl1'
        elif leaf_role == DoorLabel.LeafRole.PASSIVE:
            suffix = '_dbl2'
        else:
            suffix = ''

        if suffix:
            name, ext = os.path.splitext(raw_filename)
            return (f'{name}{suffix}{ext}' if ext else f'{name}{suffix}'), rebate, routing_obj

        return raw_filename, rebate, routing_obj

    @classmethod
    def _build_machine_context(
            cls,
            label_type: int,
            draft: dict[str, Any],
            spec: Any,
            engraving_data: dict[str, Any],
            cnc_program: str = '',
            rebate: bool = False,
            macros: dict[str, Any] | None = None,
            state: ItemRuntimeState | None = None,
            cache: OrderReferenceCache | None = None,
            base_width_cm: float | None = None,
            base_width_bottom_cm: float | None = None,
            base_height_cm: float | None = None,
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
    def _resolve_hardware_macro(
            hardware_id: int | None,
            state: ItemRuntimeState,
            cache: OrderReferenceCache,
    ) -> CustomizerProductionData | None:
        """Resolves CustomizerProductionData from active customizers first, then by hardware_id or common_name."""
        if not hardware_id:
            return None

        # 1. Exact match among active group customizers.
        for gc in getattr(state, 'customizers', None) or []:
            cust = getattr(gc, 'customizer', None)
            if cust and cust.hardware_id == hardware_id:
                macro = cache.customizer_macros.get(cust.id)
                if macro is not None:
                    return macro

        # 2. Direct reverse lookup by hardware_id (BOM default or substitute).
        macro = cache.hardware_macros_by_hw_id.get(hardware_id)
        if macro is not None:
            return macro

        # 3. Fallback by matching common_name and role (WC/CYLINDER/KEY variants).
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

    @staticmethod
    def _format_hardware_label(base_name: str, macro: CustomizerProductionData | None) -> str:
        """Formats operator-facing lock/hinge label text."""
        if macro and macro.label_name and macro.label_name.strip():
            return macro.label_name.strip()[:128]
        return (base_name or '')[:128]

    @staticmethod
    def _build_addons_summary(spec: Any) -> str:
        """Builds a pipe-separated summary of label customizers."""
        parts: list[str] = []
        for c in spec.label_customizers or []:
            p_strs = [f'{p.label}:{p.value}' for p in (c.params or [])]
            if p_strs:
                parts.append(f"{c.name} ({', '.join(p_strs)})")
            elif c.name:
                parts.append(c.name)
        return ' | '.join(parts)

    @staticmethod
    def _invert_direction_label(direction: str) -> str:
        """Inverts opening direction for the passive leaf (R<->L, ימין<->שמאל)."""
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

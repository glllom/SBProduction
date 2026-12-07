"""
Сервис построения наглядной хронологической истории заказа (Audit Timeline)
на основе OrderChangeLog и OrderSpecificationSnapshot.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from django.db.models import Count, Max, Q
from django.utils import timezone

from apps.orders.models import (
    OpeningSide,
    OpeningType,
    Order,
    OrderChangeLog,
    OrderItem,
    OrderItemsGroup,
    OrderStatus,
)
from apps.production.models import OrderSpecificationSnapshot

# Статусы, при которых заказ уже запущен в производство
PRODUCTION_STATUSES = frozenset({
    OrderStatus.IN_PRODUCTION,
    OrderStatus.PHASE1_PRODUCTION,
    OrderStatus.PHASE2_PRODUCTION,
    OrderStatus.COMPLETION_PRODUCTION,
    OrderStatus.PARTIALLY_READY,
    OrderStatus.COMPLETED,
})

# Порог объединения одновременных записей одного пользователя в одно событие
EVENT_GROUP_WINDOW = timedelta(seconds=5)

# Статические переводы служебных имён полей
_CUSTOM_FIELD_LABELS = {
    'status': 'סטטוס הזמנה',
    'width': 'רוחב',
    'width_bottom': 'רוחב תחתון',
    'height': 'גובה',
    'wall': 'עובי קיר',
    'lock height': 'גובה מנעול',
    'custom_lock_height': 'גובה מנעול מותאם',
    'hinge 1': 'גובה ציר 1',
    'hinge 2': 'גובה ציר 2',
    'hinge 3': 'גובה ציר 3',
    'hinge 4': 'גובה ציר 4',
    'hinge 5': 'גובה ציר 5',
    'custom_hinge1': 'גובה ציר 1',
    'custom_hinge2': 'גובה ציר 2',
    'custom_hinge3': 'גובה ציר 3',
    'custom_hinge4': 'גובה ציר 4',
    'custom_hinge5': 'גובה ציר 5',
    'direction': 'כיוון פתיחה',
    'opening': 'צד פתיחה',
    'mark': 'סימון דלת',
    'place': 'מיקום התקנה',
    'bottom_correction': 'קיצור נוסף',
    'comment': 'הערה',
    'sketch': 'שרטוט',
    'state': 'סטטוס דלת',
    'production_state': 'סטטוס קבוצה',
    'is_special_detail': 'פרט מיוחד',
    'is_split_installation': 'התקנה מפוצלת',
    'duplicate_measurements': 'שכפול מידות לקבוצה',
}

_VALUE_LABELS = {
    **dict(OrderStatus.choices),
    **dict(OrderItemsGroup.ProductionState.choices),
    **dict(OrderItemsGroup.PaintOption.choices),
    **dict(OrderItem.ItemState.choices),
    **dict(OpeningSide.choices),
    **dict(OpeningType.choices),
    'True': 'כן',
    'False': 'לא',
    'true': 'כן',
    'false': 'לא',
}

_RE_ITEM_PHASE = re.compile(r'^Item\s+(?P<mark>.+?)\s+(?P<field>Width|Height|Wall|Lock Height|Hinge\s+\d+)$', re.I)
_RE_DOOR_FIELD = re.compile(
    r'^door_(?P<mark>.+?)_(?P<field>custom_lock_height|custom_hinge\d|bottom_correction|width_bottom|direction|opening|height|width|wall|mark|place|comment|sketch|state)$')
_RE_GROUP_FIELD = re.compile(r'^group_(?P<gid>\d+)_(?P<field>.+)$')
_RE_WAREHOUSE_SLIP = re.compile(r'^warehouse_slip_(?P<num>\d+)$')


def _model_verbose_map(model_cls) -> Dict[str, str]:
    return {
        f.name: str(getattr(f, 'verbose_name', f.name))
        for f in model_cls._meta.concrete_fields
    }


_ORDER_FIELD_LABELS = _model_verbose_map(Order)
_GROUP_FIELD_LABELS = _model_verbose_map(OrderItemsGroup)
_ITEM_FIELD_LABELS = _model_verbose_map(OrderItem)


def _format_user_name(user) -> str:
    if not user:
        return 'מערכת'
    full = (user.get_full_name() or '').strip() if hasattr(user, 'get_full_name') else ''
    return full or getattr(user, 'username', str(user))


def _format_value(raw_val: Optional[str], field_key: str = '') -> str:
    if raw_val is None:
        return '—'
    text = str(raw_val).strip()
    if not text or text == 'None':
        return '—'

    # Красивый вывод JSON от duplicate_measurements
    if field_key == 'duplicate_measurements' and text.startswith('{'):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                parts = []
                for k, v in parsed.items():
                    lbl = _CUSTOM_FIELD_LABELS.get(k, _ITEM_FIELD_LABELS.get(k, k))
                    v_str = _VALUE_LABELS.get(str(v), str(v)) if v not in (None, '') else '—'
                    parts.append(f'{lbl}: {v_str}')
                return ' | '.join(parts) if parts else '—'
        except (ValueError, TypeError):
            pass

    if text.startswith('From door #'):
        return f"מדלת {text.replace('From door #', '').strip()}"

    if text in _VALUE_LABELS:
        return _VALUE_LABELS[text]

    return text


def _parse_changelog_row(log: OrderChangeLog, groups_map: Dict[int, str]) -> Dict[str, Any]:
    """Разбирает одну строку OrderChangeLog в человекочитаемый формат."""
    raw_name = (log.field_name or '').strip()

    scope = 'order'  # order | group | door | warehouse | status
    target_label = 'הזמנה'
    door_mark: Optional[str] = None
    group_id: Optional[int] = None
    is_phase_adjustment_field = False
    is_cancellation = False
    field_key = raw_name

    # 1. Смена статуса заказа
    if raw_name == 'status':
        scope = 'status'
        field_label = 'סטטוס הזמנה'
        if log.new_value == OrderStatus.CANCELED:
            is_cancellation = True

    # 2. Накладная склада
    elif m := _RE_WAREHOUSE_SLIP.match(raw_name):
        scope = 'warehouse'
        slip_num = m.group('num')
        target_label = f'תעודת ליקוט #{slip_num}'
        field_label = 'סטטוס תעודת ליקוט'

    # 3. Корректировки замеров на переходе Фаза 1 -> Фаза 2 ("Item 5 Lock Height")
    elif m := _RE_ITEM_PHASE.match(raw_name):
        scope = 'door'
        door_mark = m.group('mark').strip()
        raw_field = m.group('field').strip().lower()
        target_label = f'דלת {door_mark}'
        field_label = _CUSTOM_FIELD_LABELS.get(raw_field, raw_field)
        field_key = raw_field
        is_phase_adjustment_field = True

    # 4. Правки конкретной двери ("door_5_width")
    elif m := _RE_DOOR_FIELD.match(raw_name):
        scope = 'door'
        door_mark = m.group('mark').strip()
        raw_field = m.group('field').strip()
        target_label = f'דלת {door_mark}'
        field_label = _CUSTOM_FIELD_LABELS.get(raw_field, _ITEM_FIELD_LABELS.get(raw_field, raw_field))
        field_key = raw_field
        if raw_field == 'state' and log.new_value == OrderItem.ItemState.CANCELED:
            is_cancellation = True

    # 5. Правки группы ("group_12_color_frames")
    elif m := _RE_GROUP_FIELD.match(raw_name):
        scope = 'group'
        group_id = int(m.group('gid'))
        raw_field = m.group('field').strip()
        target_label = groups_map.get(group_id, f'קבוצה #{group_id}')
        field_label = _CUSTOM_FIELD_LABELS.get(raw_field, _GROUP_FIELD_LABELS.get(raw_field, raw_field))
        field_key = raw_field
        if raw_field == 'production_state' and log.new_value == OrderItemsGroup.ProductionState.CANCELED:
            is_cancellation = True

    # 6. Поля шапки заказа
    else:
        scope = 'order'
        field_label = _ORDER_FIELD_LABELS.get(raw_name, _CUSTOM_FIELD_LABELS.get(raw_name, raw_name))

    return {
        'id': log.id,
        'scope': scope,
        'target_label': target_label,
        'door_mark': door_mark,
        'group_id': group_id,
        'field_key': field_key,
        'field_label': field_label,
        'old_value': _format_value(log.old_value, field_key=field_key),
        'new_value': _format_value(log.new_value, field_key=field_key),
        'raw_old': log.old_value,
        'raw_new': log.new_value,
        'is_phase_adjustment_field': is_phase_adjustment_field,
        'is_cancellation': is_cancellation,
    }


def _natural_mark_key(mark: str) -> Tuple[int, str]:
    return (int(mark), '') if str(mark).isdigit() else (999999, str(mark))


class OrderAuditService:
    """Формирует список заказов для аудита и детальную ленту изменений заказа."""

    @staticmethod
    def get_orders_overview(query: str = '', only_post_production: bool = False, limit: int = 80) -> List[
        Dict[str, Any]]:
        qs = (
            Order.objects.annotate(
                changes_count=Count('changelogs', distinct=True),
                snapshots_count=Count('specification_snapshots', distinct=True),
                last_change_at=Max('changelogs__timestamp'),
                last_snapshot_at=Max('specification_snapshots__created_at'),
            )
            .filter(Q(changes_count__gt=0) | Q(snapshots_count__gt=0))
        )

        if query:
            qs = qs.filter(
                Q(order_number__icontains=query)
                | Q(customer__icontains=query)
            )

        if only_post_production:
            qs = qs.exclude(status=OrderStatus.NEW)

        orders = list(qs.order_by('-last_change_at', '-last_snapshot_at', '-id')[:limit])
        if not orders:
            return []

        order_ids = [o.id for o in orders]

        # Последний пользователь, правивший каждый заказ (одним запросом)
        last_user_by_order: Dict[int, str] = {}
        recent_logs = (
            OrderChangeLog.objects.filter(order_id__in=order_ids)
            .select_related('user')
            .order_by('order_id', '-timestamp', '-id')
        )
        for lg in recent_logs:
            if lg.order_id not in last_user_by_order:
                last_user_by_order[lg.order_id] = _format_user_name(lg.user)

        results = []
        for o in orders:
            last_activity = max(
                [dt for dt in (o.last_change_at, o.last_snapshot_at, o.created_at) if dt is not None],
                default=o.created_at,
            )
            results.append({
                'order': o,
                'changes_count': o.changes_count,
                'snapshots_count': o.snapshots_count,
                'last_activity': last_activity,
                'last_user': last_user_by_order.get(o.id, '—'),
                'is_in_or_after_prod': o.status != OrderStatus.NEW,
            })

        results.sort(key=lambda r: r['last_activity'] or timezone.now(), reverse=True)
        return results

    @classmethod
    def build_order_timeline(cls, order: Order) -> Dict[str, Any]:
        # Карта групп для читаемых подписей ("קבוצה #12 — שם דגם")
        groups = list(
            order.groups.select_related('product').order_by('id')
        )
        groups_map: Dict[int, str] = {}
        for idx, g in enumerate(groups, start=1):
            prod_name = getattr(g.product, 'name', '') or ''
            groups_map[g.id] = f'קבוצה {idx} ({prod_name})' if prod_name else f'קבוצה #{g.id}'

        logs = list(
            order.changelogs.select_related('user').order_by('timestamp', 'id')
        )
        snapshots = list(
            order.specification_snapshots.select_related('created_by').order_by('created_at', 'id')
        )

        # 1. Группируем последовательные записи одного пользователя в пределах 5 секунд
        grouped_log_batches: List[List[OrderChangeLog]] = []
        for lg in logs:
            if (
                    grouped_log_batches
                    and grouped_log_batches[-1][0].user_id == lg.user_id
                    and abs(lg.timestamp - grouped_log_batches[-1][-1].timestamp) <= EVENT_GROUP_WINDOW
            ):
                grouped_log_batches[-1].append(lg)
            else:
                grouped_log_batches.append([lg])

        # 2. Собираем единый хронологический список сырых событий
        raw_events: List[Dict[str, Any]] = []

        # Веха создания заказа
        raw_events.append({
            'kind': 'created',
            'timestamp': order.created_at,
            'user_name': 'מערכת',
            'sort_priority': 0,
        })

        for batch in grouped_log_batches:
            raw_events.append({
                'kind': 'changelog',
                'timestamp': batch[0].timestamp,
                'user_name': _format_user_name(batch[0].user),
                'logs': batch,
                'sort_priority': 1,
            })

        for snap in snapshots:
            spec_data = snap.spec_data if isinstance(snap.spec_data, dict) else {}
            batches_dict = spec_data.get('batches') or {}
            items_count = sum(len(v or []) for v in batches_dict.values()) if isinstance(batches_dict, dict) else 0
            raw_events.append({
                'kind': 'snapshot',
                'timestamp': snap.created_at,
                'user_name': _format_user_name(snap.created_by),
                'snapshot': snap,
                'snapshot_label': snap.get_snapshot_type_display(),
                'batches_count': len(batches_dict) if isinstance(batches_dict, dict) else 0,
                'items_count': items_count,
                'sort_priority': 2,
            })

        raw_events.sort(key=lambda e: (e['timestamp'], e['sort_priority']))

        # 3. Проходим события по времени, отслеживая текущую фазу и классифицируя каждое событие
        timeline: List[Dict[str, Any]] = []
        current_status = OrderStatus.NEW
        has_ever_entered_production = False

        participants = set()
        door_marks = set()
        post_production_edits_count = 0
        phase_adjustments_count = 0

        for ev in raw_events:
            if ev['user_name'] and ev['user_name'] != 'מערכת':
                participants.add(ev['user_name'])

            if ev['kind'] == 'created':
                timeline.append({
                    'kind': 'created',
                    'category': 'milestone',
                    'badge_text': 'יצירת הזמנה',
                    'badge_class': 'text-bg-secondary',
                    'accent_class': 'border-secondary-subtle',
                    'icon': 'bi-plus-circle',
                    'title': f'ההזמנה נוצרה במערכת (מס׳ {order.order_number})',
                    'timestamp': ev['timestamp'],
                    'user_name': ev['user_name'],
                    'stage_label': OrderStatus.NEW.label,
                    'is_post_production': False,
                    'door_marks': [],
                    'rows': [],
                })
                continue

            if ev['kind'] == 'snapshot':
                snap = ev['snapshot']
                if snap.snapshot_type == OrderSpecificationSnapshot.SnapshotType.PHASE1:
                    has_ever_entered_production = True
                elif snap.snapshot_type in (
                        OrderSpecificationSnapshot.SnapshotType.PHASE2,
                        OrderSpecificationSnapshot.SnapshotType.PHASE2_COMPLETION,
                ):
                    has_ever_entered_production = True

                timeline.append({
                    'kind': 'snapshot',
                    'category': 'milestone',
                    'badge_text': 'חישוב מפרט (Snapshot)',
                    'badge_class': 'text-bg-primary',
                    'accent_class': 'border-primary-subtle',
                    'icon': 'bi-cpu',
                    'title': f"נשמר מפרט ייצור — {ev['snapshot_label']}",
                    'subtitle': f"{ev['batches_count']} מנות · {ev['items_count']} פריטים במפרט",
                    'timestamp': ev['timestamp'],
                    'user_name': ev['user_name'],
                    'stage_label': OrderStatus(
                        current_status).label if current_status in OrderStatus.values else current_status,
                    'is_post_production': False,
                    'door_marks': [],
                    'rows': [],
                })
                continue

            # Обработка пакета записей OrderChangeLog
            parsed_rows = [_parse_changelog_row(lg, groups_map) for lg in ev['logs']]
            status_rows = [r for r in parsed_rows if r['scope'] == 'status']
            non_status_rows = [r for r in parsed_rows if r['scope'] != 'status']
            warehouse_rows = [r for r in parsed_rows if r['scope'] == 'warehouse']
            door_rows = [r for r in parsed_rows if r['scope'] == 'door']
            ev_door_marks = sorted(
                {r['door_mark'] for r in parsed_rows if r['door_mark']},
                key=_natural_mark_key,
            )
            door_marks.update(ev_door_marks)

            # Обновляем состояние фазы (учитываем переход, если в этом же пакете есть смена статуса)
            status_before = current_status
            if status_rows:
                last_new_status = status_rows[-1]['raw_new']
                if last_new_status in OrderStatus.values:
                    current_status = last_new_status
                if current_status in PRODUCTION_STATUSES:
                    has_ever_entered_production = True

            # Классификация события
            has_cancellation = any(r['is_cancellation'] for r in parsed_rows)
            is_phase1_to_phase2_adjustment = (
                    any(r['is_phase_adjustment_field'] for r in parsed_rows)
                    or (
                            status_before == OrderStatus.PHASE1_READY
                            and bool(door_rows)
                    )
            )
            is_status_only = bool(status_rows) and not non_status_rows
            is_warehouse_only = bool(warehouse_rows) and len(warehouse_rows) == len(parsed_rows)
            is_post_production = (
                    has_ever_entered_production
                    and not is_status_only
                    and not is_phase1_to_phase2_adjustment
                    and not is_warehouse_only
                    and status_before != OrderStatus.NEW
            )

            # Определяем категорию, заголовок и стиль
            if has_cancellation:
                category = 'doors' if door_rows else 'groups'
                badge_text = 'ביטול (פורס-מז׳ור)'
                badge_class = 'text-bg-danger'
                accent_class = 'border-danger'
                icon = 'bi-x-octagon'
                title = 'בוצע ביטול בהזמנה'
                if is_post_production:
                    post_production_edits_count += 1
            elif is_phase1_to_phase2_adjustment:
                category = 'doors'
                badge_text = "כיוונון מדידות שלב א' → ב'"
                badge_class = 'text-bg-info'
                accent_class = 'border-info'
                icon = 'bi-rulers'
                title = "עדכון מידות וגבהים בין שלב א' לשלב ב'"
                if status_rows:
                    title += f" ({status_rows[-1]['old_value']} → {status_rows[-1]['new_value']})"
                phase_adjustments_count += 1
            elif is_status_only:
                category = 'milestone'
                badge_text = 'שינוי סטטוס'
                badge_class = 'text-bg-dark'
                accent_class = 'border-dark-subtle'
                icon = 'bi-arrow-left-right'
                st = status_rows[-1]
                title = f"סטטוס שונה: {st['old_value']} → {st['new_value']}"
            elif is_warehouse_only:
                category = 'warehouse'
                is_unlock = any('UNLOCKED' in str(r['raw_new'] or '') for r in warehouse_rows)
                badge_text = 'פתיחת תעודת ליקוט' if is_unlock else 'תעודת ליקוט מחסן'
                badge_class = 'text-bg-warning' if is_unlock else 'text-bg-success'
                accent_class = 'border-warning' if is_unlock else 'border-success-subtle'
                icon = 'bi-unlock' if is_unlock else 'bi-box-seam'
                title = warehouse_rows[0]['target_label']
            elif is_post_production:
                category = 'doors' if door_rows else 'groups'
                badge_text = 'שינוי לאחר ירידה לייצור'
                badge_class = 'text-bg-warning'
                accent_class = 'border-warning'
                icon = 'bi-exclamation-diamond'
                title = cls._compose_edit_title(parsed_rows)
                post_production_edits_count += 1
            else:
                category = 'doors' if door_rows else 'groups'
                badge_text = 'עריכה לפני ייצור'
                badge_class = 'text-bg-light border text-dark'
                accent_class = 'border-light-subtle'
                icon = 'bi-pencil-square'
                title = cls._compose_edit_title(parsed_rows)

            timeline.append({
                'kind': 'changelog',
                'category': category,
                'badge_text': badge_text,
                'badge_class': badge_class,
                'accent_class': accent_class,
                'icon': icon,
                'title': title,
                'timestamp': ev['timestamp'],
                'user_name': ev['user_name'],
                'stage_label': (
                    OrderStatus(status_before).label
                    if status_before in OrderStatus.values else status_before
                ),
                'is_post_production': is_post_production,
                'is_phase_adjustment': is_phase1_to_phase2_adjustment,
                'door_marks': ev_door_marks,
                'rows': parsed_rows,
            })

        has_phase1_snap = any(
            s.snapshot_type == OrderSpecificationSnapshot.SnapshotType.PHASE1 for s in snapshots
        )
        has_phase2_snap = any(
            s.snapshot_type == OrderSpecificationSnapshot.SnapshotType.PHASE2 for s in snapshots
        )

        return {
            'order': order,
            'timeline': timeline,
            'total_events': len(timeline),
            'total_field_changes': len(logs),
            'snapshots_count': len(snapshots),
            'post_production_edits_count': post_production_edits_count,
            'phase_adjustments_count': phase_adjustments_count,
            'participants': sorted(participants),
            'door_marks': sorted(door_marks, key=_natural_mark_key),
            'can_compare_snapshots': (
                    has_phase1_snap
                    and has_phase2_snap
                    and order.status == OrderStatus.PHASE2_PRODUCTION
            ),
        }

    @staticmethod
    def _compose_edit_title(rows: List[Dict[str, Any]]) -> str:
        scopes = {r['scope'] for r in rows}
        targets = []
        for r in rows:
            if r['target_label'] not in targets:
                targets.append(r['target_label'])

        if len(targets) == 1:
            return f"עדכון {targets[0]} ({len(rows)} שדות)" if len(
                rows) > 1 else f"עדכון {targets[0]} — {rows[0]['field_label']}"
        if scopes == {'door'}:
            return f"עדכון מידות/פרטים ב-{len(targets)} דלתות ({len(rows)} שינויים)"
        return f"עדכון {len(rows)} שדות בהזמנה"

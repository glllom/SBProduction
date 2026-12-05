"""
Сервис пакетной печати наклеек DoorLabel через BarTender 2016 Web Service Integration
и динамического расчёта статусов печати по батчам.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Dict, Iterable, List, Optional, Tuple

from django.conf import settings
from django.db.models import F, QuerySet
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from apps.orders.models import Order, OrderItem, OrderItemsGroup
from apps.production.models import DoorLabel

PRE_ROUGHING_TYPES = (
    int(DoorLabel.LabelType.PRE_ROUGHING),
)
ROUGHING_TYPES = (
    int(DoorLabel.LabelType.ROUGHING),
)
FINISHING_TYPES = (
    int(DoorLabel.LabelType.FINISHING),
)


def get_order_active_labels_qs(order: Order) -> QuerySet[DoorLabel]:
    """Возвращает активные наклейки заказа (исключая отменённые двери и группы)."""
    return (
        DoorLabel.objects.filter(order=order)
        .exclude(order_item__state=OrderItem.ItemState.CANCELED)
        .exclude(order_item__group__production_state=OrderItemsGroup.ProductionState.CANCELED)
        .select_related('order_item__group')
    )


def get_order_label_batch_stats(order: Order) -> Dict[str, Dict[str, int]]:
    """
    Считает статистику печати по каждому батчу заказа одним SQL-запросом.
    Возвращает словарь вида:
        {
            "1": {"r_total": 4, "r_printed": 4, "f_total": 2, "f_printed": 0, "all_total": 6, "all_printed": 4},
            ...
        }
    """
    rows = (
        get_order_active_labels_qs(order)
        .values_list('order_item__group__batch_number', 'label_type', 'print_count')
    )

    stats: Dict[str, Dict[str, int]] = {}
    for batch_num, label_type, print_count in rows:
        if batch_num is None:
            continue
        key = str(batch_num)
        bucket = stats.setdefault(key, {
            'p_total': 0,
            'p_printed': 0,
            'r_total': 0,
            'r_printed': 0,
            'f_total': 0,
            'f_printed': 0,
            'all_total': 0,
            'all_printed': 0,
        })
        is_printed = int(print_count or 0) > 0
        bucket['all_total'] += 1
        if is_printed:
            bucket['all_printed'] += 1

        if label_type in PRE_ROUGHING_TYPES:
            bucket['p_total'] += 1
            if is_printed:
                bucket['p_printed'] += 1
        elif label_type in ROUGHING_TYPES:
            bucket['r_total'] += 1
            if is_printed:
                bucket['r_printed'] += 1
        elif label_type in FINISHING_TYPES:
            bucket['f_total'] += 1
            if is_printed:
                bucket['f_printed'] += 1

    return stats


def _natural_mark_key(raw_mark: Optional[str]) -> List:
    text = str(raw_mark or '').strip()
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r'(\d+)', text)]


def sort_labels_for_print(labels: Iterable[DoorLabel]) -> List[DoorLabel]:
    """Сортировка наклеек: батч -> натуральный номер двери -> роль створки -> тип наклейки."""

    def _key(lbl: DoorLabel):
        group = getattr(getattr(lbl, 'order_item', None), 'group', None)
        batch_num = group.batch_number if (group and group.batch_number is not None) else 0
        return (batch_num, _natural_mark_key(lbl.item_mark), lbl.leaf_role, lbl.label_type, lbl.id)

    return sorted(labels, key=_key)


def _format_csv_value(val) -> str:
    if val is None:
        return ''
    if isinstance(val, bool):
        return '1' if val else '0'
    if hasattr(val, 'isoformat'):
        return val.isoformat()
    # Убираем сырые переносы строк внутри ячеек, чтобы парсер CSV в BarTender 2016 не рвал строки
    text = str(val).replace('\r\n', ' | ').replace('\n', ' | ').replace('\r', ' ')
    return text.strip()


def build_labels_csv_bytes(labels: Iterable[DoorLabel]) -> bytes:
    """
    Генерирует UTF-8 CSV с BOM и точными именами колонок таблицы production_doorlabel.
    """
    fields = list(DoorLabel._meta.concrete_fields)
    buf = io.StringIO()
    buf.write('\ufeff')  # UTF-8 BOM для корректного чтения иврита в BarTender 2016
    writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator='\r\n')
    writer.writerow([f.column for f in fields])

    for lbl in labels:
        writer.writerow([_format_csv_value(getattr(lbl, f.attname)) for f in fields])

    return buf.getvalue().encode('utf-8')


import os
import time
import uuid
from pathlib import Path


def send_csv_to_bartender(csv_bytes: bytes) -> Tuple[bool, str]:
    """
    Записывает CSV в сетевую папку PrintDrop (атомарно через .part -> .csv)
    и ждёт переноса файла в Done или Error службой BarTender Integration Service.
    Возвращает (success, error_message).
    """
    drop_dir_raw = (getattr(settings, 'BARTENDER_DROP_DIR', '') or '').strip()
    if not drop_dir_raw:
        return False, 'לא הוגדרה תיקיית הדפסה (BARTENDER_DROP_DIR) בהגדרות.'

    drop_dir = Path(drop_dir_raw)
    done_dir = drop_dir / 'Done'
    error_dir = drop_dir / 'Error'
    timeout = int(getattr(settings, 'BARTENDER_INTEGRATION_TIMEOUT', 45))

    base_name = f'door_labels_{uuid.uuid4().hex[:12]}'
    csv_name = f'{base_name}.csv'
    part_path = drop_dir / f'{base_name}.part'
    csv_path = drop_dir / csv_name
    done_path = done_dir / csv_name
    error_path = error_dir / csv_name

    try:
        drop_dir.mkdir(parents=True, exist_ok=True)
        done_dir.mkdir(parents=True, exist_ok=True)
        error_dir.mkdir(parents=True, exist_ok=True)

        with open(part_path, 'wb') as f:
            f.write(csv_bytes)
            f.flush()
            os.fsync(f.fileno())

        os.replace(part_path, csv_path)
    except OSError as exc:
        try:
            if part_path.exists():
                part_path.unlink()
        except OSError:
            pass
        return False, f'שגיאה בכתיבת קובץ ההדפסה לתיקיית הרשת: {exc}'

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if done_path.exists():
            return True, ''
        if error_path.exists():
            return False, f'הקובץ {csv_name} הועבר לתיקיית Error ב-BarTender.'
        time.sleep(0.5)

    return False, 'פג הזמן להמתנה לאישור מהמדפסת (Timeout). בדוק את שירות BarTender או את המדפסת.'


def mark_labels_printed(label_ids: List[int]) -> int:
    """Атомарно увеличивает print_count и обновляет last_printed_at."""
    if not label_ids:
        return 0
    return DoorLabel.objects.filter(id__in=label_ids).update(
        print_count=F('print_count') + 1,
        last_printed_at=timezone.now(),
    )


def edge_label_kiosk_view(request):
    """Минималистичная страница станции печати торцевых наклеек."""
    return render(request, 'production/edge_labels.html')


@require_GET
def edge_label_lookup_api(request):
    """
    Возвращает данные двери по номеру заказа и номеру двери из DoorLabel.
    GET ?order_number=12345&item_mark=3
    """
    order_number = (request.GET.get('order_number') or '').strip()
    item_mark = (request.GET.get('item_mark') or '').strip()

    if not order_number or not item_mark:
        return JsonResponse(
            {'ok': False, 'error': 'יש להזין מספר הזמנה ומספר דלת'},
            status=400,
        )

    label = (
        DoorLabel.objects
        .filter(order_number=order_number, item_mark=item_mark)
        .order_by('-label_type', 'leaf_role')
        .first()
    )

    if not label:
        return JsonResponse(
            {'ok': False, 'error': f'לא נמצאה דלת {item_mark} בהזמנה {order_number}'},
            status=404,
        )

    # Точка расширения на будущее: здесь можно будет отмечать стадию готовности конкретной двери

    return JsonResponse({
        'ok': True,
        'order_number': str(label.order_number),
        'item_mark': str(label.item_mark),
        'client_name': label.client_name or '',
        'total_items': label.total_items or 0,
        'product_family_name': label.product_family_name or '',
        'is_paint': bool(label.is_paint),
    })

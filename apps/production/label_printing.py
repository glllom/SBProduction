"""
Сервис пакетной печати наклеек DoorLabel через BarTender 2016 Web Service Integration
и динамического расчёта статусов печати по батчам.
"""

from __future__ import annotations

import csv
import io
import json
import re
import urllib.error
import urllib.request
from typing import Dict, Iterable, List, Optional, Tuple

from django.conf import settings
from django.db.models import F, QuerySet
from django.utils import timezone

from apps.orders.models import Order, OrderItem, OrderItemsGroup
from apps.production.models import DoorLabel

ROUGHING_TYPES = (
    int(DoorLabel.LabelType.PRE_ROUGHING),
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

        if label_type in ROUGHING_TYPES:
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
    writer = csv.writer(buf, lineterminator='\r\n')
    writer.writerow([f.column for f in fields])

    for lbl in labels:
        writer.writerow([_format_csv_value(getattr(lbl, f.attname)) for f in fields])

    return buf.getvalue().encode('utf-8')


def send_csv_to_bartender(csv_bytes: bytes) -> Tuple[bool, str]:
    """
    Отправляет CSV в BarTender 2016 Web Service Integration.
    Возвращает (success, error_message).
    """
    bt_url = (getattr(settings, 'BARTENDER_INTEGRATION_URL', '') or '').strip()
    if not bt_url:
        return False, 'כתובת שרת ההדפסה (BARTENDER_INTEGRATION_URL) לא מוגדרת בהגדרות.'

    timeout = int(getattr(settings, 'BARTENDER_INTEGRATION_TIMEOUT', 45))
    req = urllib.request.Request(
        bt_url,
        data=csv_bytes,
        headers={'Content-Type': 'text/csv; charset=utf-8'},
        method='POST',
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = getattr(resp, 'status', 200)
            body_text = resp.read().decode('utf-8', errors='replace').strip()
            if status_code >= 400:
                return False, f'שרת BarTender החזיר שגיאה HTTP {status_code}: {body_text[:200]}'

            # BarTender Integration может вернуть 200 OK с JSON-статусом Faulted/Error
            if body_text.startswith('{'):
                try:
                    data = json.loads(body_text)
                    bt_status = str(data.get('Status') or data.get('status') or '').lower()
                    if bt_status in ('faulted', 'error', 'failed') or data.get('HasErrors') is True:
                        err = data.get('ErrorMessage') or data.get('Message') or body_text[:200]
                        return False, f'שגיאת הדפסה ב-BarTender: {err}'
                except ValueError:
                    pass

            return True, ''
    except urllib.error.HTTPError as exc:
        err_body = ''
        try:
            err_body = exc.read().decode('utf-8', errors='replace')[:200]
        except Exception:
            pass
        return False, f'שגיאה משרת BarTender (HTTP {exc.code}): {err_body or exc.reason}'
    except urllib.error.URLError as exc:
        return False, f'אין תקשורת עם מחשב ההדפסה (BarTender): {exc.reason}'
    except TimeoutError:
        return False, 'פג הזמן להמתנה לאישור מהמדפסת (Timeout). בדוק אם חסרה מדבקה/רדיד או שהמדפסת כבויה.'
    except Exception as exc:
        return False, f'שגיאה לא צפויה בשליחה להדפסה: {exc}'


def mark_labels_printed(label_ids: List[int]) -> int:
    """Атомарно увеличивает print_count и обновляет last_printed_at."""
    if not label_ids:
        return 0
    return DoorLabel.objects.filter(id__in=label_ids).update(
        print_count=F('print_count') + 1,
        last_printed_at=timezone.now(),
    )

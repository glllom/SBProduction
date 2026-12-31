"""
מודולי לוח הבקרה הראשי:
1. הזמנות מעוכבות ובסיכון (delayed_orders_view)
2. מרכז ניהול מחסן וליקוט (warehouse_hub_view)
3. סטטיסטיקה ודוחות ביצועים (analytics_dashboard_view)
+ פונקציית עזר get_dashboard_card_badges() למונים חיים בכרטיסי לוח הבקרה.
"""

from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from apps.orders.models import (
    Order,
    OrderItem,
    OrderItemsGroup,
    OrderStatus,
    OrderWarehouseItem,
    OrderWarehouseSlip,
)
from apps.orders.utils import add_israeli_working_days
from apps.production.models import ItemStationProgress, StationStatus
from apps.production.warehouse_service import WarehousePackingSlipService

ACTIVE_ORDER_EXCLUDE_STATUSES = (OrderStatus.COMPLETED, OrderStatus.CANCELED)
ACTIVE_GROUP_EXCLUDE_STATES = (OrderItemsGroup.ProductionState.CANCELED,)
AT_RISK_DAYS = 3
PRE_PRODUCTION_SLA_DAYS = 2

PRODUCTION_EXCLUDE_STATUSES = (
    OrderStatus.PENDING_APPROVAL,
    OrderStatus.COMPLETED,
    OrderStatus.CANCELED,
)


def _safe_reverse(candidates: tuple[str, ...], args=None, fallback: str = '') -> str:
    """מנסה לייצר כתובת URL מרשימת שמות אפשריים ללא קריסה (NoReverseMatch)."""
    for name in candidates:
        try:
            return reverse(name, args=args or [])
        except NoReverseMatch:
            continue
    return fallback


def _order_detail_url(order_id: int) -> str:
    return _safe_reverse(
        ('order-detail', 'orders:order-detail', 'order_detail'),
        args=[order_id],
        fallback=f'/orders/{order_id}/',
    )


def _order_warehouse_url(order_id: int, slip_id: int | None = None) -> str:
    base = reverse('production:order-warehouse-setup', args=[order_id])
    if slip_id:
        return f'{base}?slip={slip_id}'
    return base


def _order_tracking_url(order: Order) -> str:
    url = _safe_reverse(
        ('production:order-tracking-detail', 'production:order_tracking_detail'),
        args=[order.id],
    )
    if url:
        return url
    list_url = _safe_reverse(('production:order-tracking-list',), fallback='/production/tracking/orders/')
    return f'{list_url}?q={order.order_number}'


def _collect_order_progress_summary(order_ids: list[int]) -> dict[int, dict]:
    """
    אוסף בשאילתה אחת התקדמות תחנות, חריגות (דילוגים) ותחנת צוואר בקבוק לכל הזמנה.
    """
    if not order_ids:
        return {}

    qs = (
        ItemStationProgress.objects.filter(item__group__order_id__in=order_ids)
        .exclude(item__state=OrderItem.ItemState.CANCELED)
        .exclude(item__group__production_state=OrderItemsGroup.ProductionState.CANCELED)
        .select_related('station', 'item__group')
        .order_by('sequence', 'station__order', 'id')
    )

    by_order = defaultdict(lambda: {
        'total': 0,
        'done': 0,
        'per_item': defaultdict(list),
        'pending_by_station': Counter(),
        'station_min_seq': {},
        'station_names': {},
    })

    for prog in qs:
        oid = prog.item.group.order_id
        rec = by_order[oid]
        rec['total'] += 1
        if prog.status in (StationStatus.COMPLETED, StationStatus.SKIPPED):
            rec['done'] += 1
        else:
            rec['pending_by_station'][prog.station_id] += 1
            prev_seq = rec['station_min_seq'].get(prog.station_id, 999999)
            rec['station_min_seq'][prog.station_id] = min(prev_seq, prog.sequence)
            rec['station_names'][prog.station_id] = prog.station.name

        rec['per_item'][prog.item_id].append((prog.sequence, prog.status, prog.station.name))

    result: dict[int, dict] = {}
    for oid, rec in by_order.items():
        bypassed_stations = set()
        for steps in rec['per_item'].values():
            max_active = max(
                (seq for seq, st, _ in steps if st in (StationStatus.COMPLETED, StationStatus.IN_PROGRESS)),
                default=-1,
            )
            for seq, st, st_name in steps:
                if st == StationStatus.PENDING and seq < max_active:
                    bypassed_stations.add(st_name)

        bottleneck_name = ''
        bottleneck_qty = 0
        if rec['pending_by_station']:
            # בוחרים את התחנה המוקדמת ביותר במסלול שעדיין ממתינה לביצוע
            first_st_id = min(
                rec['pending_by_station'].keys(),
                key=lambda sid: (rec['station_min_seq'].get(sid, 999999), -rec['pending_by_station'][sid]),
            )
            bottleneck_name = rec['station_names'].get(first_st_id, '')
            bottleneck_qty = rec['pending_by_station'][first_st_id]

        total = rec['total']
        done = rec['done']
        result[oid] = {
            'total_steps': total,
            'done_steps': done,
            'progress_pct': int(round((done / total) * 100)) if total else 0,
            'has_anomaly': bool(bypassed_stations),
            'bypassed_names': sorted(bypassed_stations),
            'bottleneck_station': bottleneck_name,
            'bottleneck_qty': bottleneck_qty,
        }

    return result


# ==============================================================================
# 0. מונים חיים לכרטיסי לוח הבקרה הראשי (Dashboard)
# ==============================================================================


def get_dashboard_card_badges() -> dict:
    """Return lightweight summary metrics for the main dashboard cards."""
    today = timezone.localdate()
    active_orders = Order.objects.exclude(status__in=ACTIVE_ORDER_EXCLUDE_STATUSES)
    production_orders = Order.objects.exclude(status__in=PRODUCTION_EXCLUDE_STATUSES)

    delayed_count = production_orders.filter(completion_date__lt=today).count()
    at_risk_count = production_orders.filter(
        completion_date__gte=today,
        completion_date__lte=today + timedelta(days=AT_RISK_DAYS),
    ).count()

    warehouse_drafts = OrderWarehouseSlip.objects.filter(
        state=OrderWarehouseSlip.State.DRAFT,
    ).exclude(order__status__in=PRODUCTION_EXCLUDE_STATUSES).count()

    warehouse_unprinted = OrderWarehouseSlip.objects.filter(
        state=OrderWarehouseSlip.State.LOCKED,
        print_count=0,
    ).exclude(order__status__in=PRODUCTION_EXCLUDE_STATUSES).count()

    active_doors = (
        OrderItem.objects.filter(state=OrderItem.ItemState.ACTIVE)
        .exclude(group__production_state__in=[
            OrderItemsGroup.ProductionState.CANCELED,
            OrderItemsGroup.ProductionState.COMPLETED,
        ])
        .exclude(group__order__status__in=PRODUCTION_EXCLUDE_STATUSES)
        .count()
    )

    pre_prod_orders = Order.objects.filter(
        status__in=(OrderStatus.PENDING_APPROVAL, OrderStatus.NEW),
    ).only('id', 'status', 'created_at', 'approved_at')

    pending_approval_total = 0
    pending_approval_overdue = 0
    new_orders_total = 0
    new_orders_overdue = 0

    for order in pre_prod_orders:
        if order.status == OrderStatus.PENDING_APPROVAL:
            pending_approval_total += 1
            base_date = timezone.localdate(order.returned_at or order.created_at)
            if today > add_israeli_working_days(base_date, PRE_PRODUCTION_SLA_DAYS):
                pending_approval_overdue += 1
        else:
            new_orders_total += 1
            ref_dt = order.approved_at or order.created_at
            base_date = timezone.localdate(ref_dt)
            if today > add_israeli_working_days(base_date, PRE_PRODUCTION_SLA_DAYS):
                new_orders_overdue += 1

    return {
        'delayed_count': delayed_count,
        'at_risk_count': at_risk_count,
        'warehouse_pending_count': warehouse_drafts + warehouse_unprinted,
        'warehouse_drafts': warehouse_drafts,
        'warehouse_unprinted': warehouse_unprinted,
        'active_doors_count': active_doors,
        'active_orders_count': active_orders.count(),
        'pending_approval_total': pending_approval_total,
        'pending_approval_overdue': pending_approval_overdue,
        'new_orders_total': new_orders_total,
        'new_orders_overdue': new_orders_overdue,
    }


# ==============================================================================
# 1. הזמנות מעוכבות ובסיכון (Delayed Orders)
# ==============================================================================

@login_required
def delayed_orders_view(request):
    """מסך בקרת עיכובים, הזמנות בסיכון, חריגות צביעה ודילוגי תחנות."""
    today = timezone.localdate()
    risk_limit = today + timedelta(days=AT_RISK_DAYS)

    filter_mode = (request.GET.get('mode') or 'all').strip()
    search_q = (request.GET.get('q') or '').strip()
    status_filter = (request.GET.get('status') or '').strip()

    orders_qs = (
        Order.objects.exclude(status__in=ACTIVE_ORDER_EXCLUDE_STATUSES)
        .annotate(
            active_doors=Count(
                'groups__items',
                filter=Q(
                    groups__items__state=OrderItem.ItemState.ACTIVE,
                ) & ~Q(groups__production_state=OrderItemsGroup.ProductionState.CANCELED),
                distinct=True,
            ),
            needs_paint_groups=Count(
                'groups',
                filter=(
                        ~Q(groups__production_state=OrderItemsGroup.ProductionState.CANCELED)
                        & (
                                ~Q(groups__panel_paint_option=OrderItemsGroup.PaintOption.NO_PAINT)
                                | ~Q(groups__frame_paint_option=OrderItemsGroup.PaintOption.NO_PAINT)
                        )
                ),
                distinct=True,
            ),
        )
        .order_by('completion_date', 'id')
    )

    if status_filter:
        orders_qs = orders_qs.filter(status=status_filter)

    if search_q:
        orders_qs = orders_qs.filter(
            Q(order_number__icontains=search_q) | Q(customer__icontains=search_q)
        )

    orders_list = list(orders_qs)
    progress_map = _collect_order_progress_summary([o.id for o in orders_list])

    rows = []
    kpi = {
        'overdue_orders': 0,
        'at_risk_orders': 0,
        'paint_overdue': 0,
        'anomaly_orders': 0,
        'overdue_doors': 0,
    }
    bottleneck_counter = Counter()

    for order in orders_list:
        prog = progress_map.get(order.id, {
            'total_steps': 0,
            'done_steps': 0,
            'progress_pct': 0,
            'has_anomaly': False,
            'bypassed_names': [],
            'bottleneck_station': '',
            'bottleneck_qty': 0,
        })

        days_diff = (order.completion_date - today).days if order.completion_date else None
        is_overdue = days_diff is not None and days_diff < 0
        is_at_risk = days_diff is not None and 0 <= days_diff <= AT_RISK_DAYS
        is_paint_overdue = bool(
            order.needs_paint_groups
            and order.painting_completion_date
            and order.painting_completion_date < today
        )
        has_anomaly = prog['has_anomaly']

        if is_overdue:
            kpi['overdue_orders'] += 1
            kpi['overdue_doors'] += order.active_doors or 0
            if prog['bottleneck_station']:
                bottleneck_counter[prog['bottleneck_station']] += 1
        if is_at_risk:
            kpi['at_risk_orders'] += 1
        if is_paint_overdue:
            kpi['paint_overdue'] += 1
        if has_anomaly:
            kpi['anomaly_orders'] += 1

        # כברירת מחדל מציגים כל הזמנה שיש לה בעיה/סיכון כלשהו
        is_flagged = is_overdue or is_at_risk or is_paint_overdue or has_anomaly
        if filter_mode == 'overdue' and not is_overdue:
            continue
        elif filter_mode == 'risk' and not is_at_risk:
            continue
        elif filter_mode == 'paint' and not is_paint_overdue:
            continue
        elif filter_mode == 'anomaly' and not has_anomaly:
            continue
        elif filter_mode == 'all' and not is_flagged:
            continue

        if is_overdue:
            severity = 'danger'
            severity_rank = 0
            days_overdue = abs(days_diff)
            deadline_label = f'באיחור {days_overdue} ימים' if days_overdue > 1 else 'באיחור יום אחד'
        elif is_at_risk:
            severity = 'warning'
            severity_rank = 1
            deadline_label = 'יעד היום' if days_diff == 0 else f'נותרו {days_diff} ימים'
        elif is_paint_overdue:
            severity = 'warning'
            severity_rank = 2
            deadline_label = 'חריגת צביעה'
        else:
            severity = 'info'
            severity_rank = 3
            deadline_label = 'חריגת מסלול'

        rows.append({
            'order': order,
            'active_doors': order.active_doors or 0,
            'is_overdue': is_overdue,
            'is_at_risk': is_at_risk,
            'is_paint_overdue': is_paint_overdue,
            'has_anomaly': has_anomaly,
            'days_diff': days_diff,
            'severity': severity,
            'severity_rank': severity_rank,
            'deadline_label': deadline_label,
            'progress_pct': prog['progress_pct'],
            'done_steps': prog['done_steps'],
            'total_steps': prog['total_steps'],
            'bypassed_names': prog['bypassed_names'],
            'bottleneck_station': prog['bottleneck_station'],
            'bottleneck_qty': prog['bottleneck_qty'],
            'order_url': _order_detail_url(order.id),
            'tracking_url': _order_tracking_url(order),
        })

    rows.sort(key=lambda r: (r['severity_rank'], r['days_diff'] if r['days_diff'] is not None else 9999, r['order'].id))

    top_bottlenecks = [
        {'station': st_name, 'orders_count': cnt}
        for st_name, cnt in bottleneck_counter.most_common(6)
    ]

    status_choices = [
        (code, label)
        for code, label in OrderStatus.choices
        if code not in ACTIVE_ORDER_EXCLUDE_STATUSES
    ]

    context = {
        'today': today,
        'risk_limit': risk_limit,
        'at_risk_days': AT_RISK_DAYS,
        'filter_mode': filter_mode,
        'search_q': search_q,
        'status_filter': status_filter,
        'status_choices': status_choices,
        'kpi': kpi,
        'rows': rows,
        'top_bottlenecks': top_bottlenecks,
    }
    return render(request, 'production/delayed_orders.html', context)


# ==============================================================================
# 2. מרכז ניהול מחסן וליקוט (Warehouse Hub)
# ==============================================================================

@login_required
def warehouse_hub_view(request):
    """
    מרכז ניהול מחסן:
    - טאב 1: תור תעודות ליקוט והזמנות פעילות (יצירת טיוטה, מעקב גוונים חסרים והדפסות).
    - טאב 2: ריכוז דרישות פרזול מצטבר (כולל ייצוא CSV לאקסל).
    """
    # פעולה מהירה: פתיחת טיוטת תעודת ליקוט להזמנה ישירות ממרכז המחסן
    if request.method == 'POST' and request.POST.get('action') == 'init_slip':
        order_id = request.POST.get('order_id')
        order = get_object_or_404(Order, pk=order_id)
        try:
            slip = WarehousePackingSlipService.get_or_create_active_slip(order)
            messages.success(
                request,
                f'תעודת ליקוט #{slip.number} נוצרה בהצלחה עבור הזמנה {order.order_number}.',
            )
            return redirect(_order_warehouse_url(order.id, slip.id))
        except Exception as exc:
            messages.error(request, f'שגיאה ביצירת תעודת ליקוט: {exc}')
        return redirect('production:warehouse-hub')

    today = timezone.localdate()
    active_tab = (request.GET.get('tab') or 'slips').strip()
    state_filter = (request.GET.get('state') or 'all').strip()
    search_q = (request.GET.get('q') or '').strip()
    category_filter = (request.GET.get('category') or '').strip()

    # 1. הזמנות פעילות שאינן בוטלו / הושלמו
    active_orders_qs = (
        Order.objects.exclude(status__in=ACTIVE_ORDER_EXCLUDE_STATUSES)
        .prefetch_related('warehouse_slips__items')
        .annotate(
            active_doors=Count(
                'groups__items',
                filter=Q(groups__items__state=OrderItem.ItemState.ACTIVE)
                       & ~Q(groups__production_state=OrderItemsGroup.ProductionState.CANCELED),
                distinct=True,
            ),
        )
        .order_by('completion_date', 'id')
    )

    if search_q:
        active_orders_qs = active_orders_qs.filter(
            Q(order_number__icontains=search_q) | Q(customer__icontains=search_q)
        )

    kpi = {
        'uninitialized': 0,
        'draft_slips': 0,
        'locked_unprinted': 0,
        'missing_color_items': 0,
    }

    queue_rows = []
    for order in active_orders_qs:
        slips = sorted(order.warehouse_slips.all(), key=lambda s: s.number)
        if not slips:
            kpi['uninitialized'] += 1
            row_state = 'uninitialized'
            if state_filter in ('all', 'uninitialized'):
                queue_rows.append({
                    'order': order,
                    'slip': None,
                    'row_state': row_state,
                    'doors_count': order.active_doors or 0,
                    'items_count': 0,
                    'missing_colors': 0,
                    'is_overdue': bool(order.completion_date and order.completion_date < today),
                    'order_url': _order_detail_url(order.id),
                    'warehouse_url': _order_warehouse_url(order.id),
                })
            continue

        for slip in slips:
            slip_items = list(slip.items.all())
            missing_colors = sum(
                1 for it in slip_items
                if it.is_color_required and not (it.color_name or '').strip()
            )
            kpi['missing_color_items'] += missing_colors

            if slip.state == OrderWarehouseSlip.State.DRAFT:
                kpi['draft_slips'] += 1
                row_state = 'draft'
            elif slip.print_count == 0:
                kpi['locked_unprinted'] += 1
                row_state = 'unprinted'
            else:
                row_state = 'printed'

            if state_filter == 'missing_color' and missing_colors == 0:
                continue
            elif state_filter != 'all' and state_filter != 'missing_color' and row_state != state_filter:
                continue

            queue_rows.append({
                'order': order,
                'slip': slip,
                'row_state': row_state,
                'doors_count': order.active_doors or 0,
                'items_count': len(slip_items),
                'missing_colors': missing_colors,
                'is_overdue': bool(order.completion_date and order.completion_date < today),
                'order_url': _order_detail_url(order.id),
                'warehouse_url': _order_warehouse_url(order.id, slip.id),
            })

    # 2. ריכוז דרישות פרזול פתוחות (Aggregated Demand)
    demand_qs = (
        OrderWarehouseItem.objects.exclude(order__status__in=ACTIVE_ORDER_EXCLUDE_STATUSES)
        .filter(slip__isnull=False)
    )
    if category_filter:
        demand_qs = demand_qs.filter(category=category_filter)
    if search_q and active_tab == 'demand':
        demand_qs = demand_qs.filter(
            Q(name__icontains=search_q)
            | Q(sku__icontains=search_q)
            | Q(color_name__icontains=search_q)
        )

    demand_rows_raw = (
        demand_qs.values('category', 'sku', 'name', 'color_name', 'is_color_required')
        .annotate(
            total_qty=Coalesce(
                Sum('quantity'),
                Value(Decimal('0.0')),
                output_field=DecimalField(),
            ),
            orders_count=Count('order_id', distinct=True),
        )
        .order_by('category', '-total_qty', 'name')
    )

    cat_labels = dict(OrderWarehouseItem.Category.choices)
    demand_rows = []
    for r in demand_rows_raw:
        qty_val = float(r['total_qty'] or 0)
        qty_fmt = int(qty_val) if qty_val.is_integer() else round(qty_val, 1)
        demand_rows.append({
            'category': r['category'],
            'category_label': cat_labels.get(r['category'], r['category']),
            'sku': r['sku'] or '-',
            'name': r['name'],
            'color_name': r['color_name'] or ('נדרש בחירת גוון' if r['is_color_required'] else '-'),
            'needs_color': bool(r['is_color_required'] and not (r['color_name'] or '').strip()),
            'total_qty': qty_fmt,
            'orders_count': r['orders_count'],
        })

    # ייצוא CSV לאקסל (UTF-8 עם BOM לקריאה תקינה של עברית)
    if request.GET.get('export') == 'csv':
        buf = io.StringIO()
        buf.write('\ufeff')
        writer = csv.writer(buf)
        writer.writerow(['קטגוריה', 'מק"ט', 'שם פריט', 'גוון', 'כמות כוללת', 'כמות הזמנות'])
        for item in demand_rows:
            writer.writerow([
                item['category_label'],
                item['sku'],
                item['name'],
                item['color_name'],
                item['total_qty'],
                item['orders_count'],
            ])
        resp = HttpResponse(buf.getvalue().encode('utf-8'), content_type='text/csv; charset=utf-8')
        stamp = timezone.localdate().strftime('%Y%m%d')
        resp['Content-Disposition'] = f'attachment; filename="warehouse_demand_{stamp}.csv"'
        return resp

    context = {
        'today': today,
        'active_tab': active_tab,
        'state_filter': state_filter,
        'category_filter': category_filter,
        'search_q': search_q,
        'kpi': kpi,
        'queue_rows': queue_rows,
        'demand_rows': demand_rows,
        'category_choices': OrderWarehouseItem.Category.choices,
    }
    return render(request, 'production/warehouse_hub.html', context)


# ==============================================================================
# 3. סטטיסטיקה ודוחות ביצועים (Analytics Dashboard)
# ==============================================================================

@login_required
def analytics_dashboard_view(request):
    """לוח סטטיסטיקה: נפחי ייצור, סדרות, משפחות מוצרים, עומס תחנות ולקוחות מובילים."""
    today = timezone.localdate()
    period = (request.GET.get('period') or '90d').strip()

    start_date = None
    if period == '30d':
        start_date = today - timedelta(days=30)
    elif period == '90d':
        start_date = today - timedelta(days=90)
    elif period == 'year':
        start_date = today.replace(month=1, day=1)
    else:
        period = 'all'

    orders_qs = Order.objects.exclude(status=OrderStatus.CANCELED)
    items_qs = (
        OrderItem.objects.filter(state=OrderItem.ItemState.ACTIVE)
        .exclude(group__production_state=OrderItemsGroup.ProductionState.CANCELED)
        .exclude(group__order__status=OrderStatus.CANCELED)
    )
    completed_scans_qs = ItemStationProgress.objects.filter(status=StationStatus.COMPLETED)

    if start_date:
        orders_qs = orders_qs.filter(created_at__date__gte=start_date)
        items_qs = items_qs.filter(group__order__created_at__date__gte=start_date)
        completed_scans_qs = completed_scans_qs.filter(completed_at__date__gte=start_date)

    # KPI ראשיים
    total_orders = orders_qs.count()
    completed_orders = orders_qs.filter(status=OrderStatus.COMPLETED).count()
    total_doors = items_qs.count()
    completed_scans = completed_scans_qs.count()

    # אחוז עמידה בלוחות זמנים (מתוך ההזמנות הפעילות בעלות תאריך יעד)
    active_with_deadline = Order.objects.exclude(
        status__in=ACTIVE_ORDER_EXCLUDE_STATUSES
    ).filter(completion_date__isnull=False)
    total_tracked = active_with_deadline.count()
    overdue_now = active_with_deadline.filter(completion_date__lt=today).count()
    on_time_pct = int(round(((total_tracked - overdue_now) / total_tracked) * 100)) if total_tracked else 100

    avg_doors_per_order = round(total_doors / total_orders, 1) if total_orders else 0

    # גרף 1: מגמה חודשית של הזמנות ודלתות
    monthly_orders = {
        row['month'].strftime('%Y-%m'): row['cnt']
        for row in (
            orders_qs.annotate(month=TruncMonth('created_at'))
            .values('month')
            .annotate(cnt=Count('id'))
            .order_by('month')
        )
        if row['month']
    }
    monthly_doors = {
        row['month'].strftime('%Y-%m'): row['cnt']
        for row in (
            items_qs.annotate(month=TruncMonth('group__order__created_at'))
            .values('month')
            .annotate(cnt=Count('id'))
            .order_by('month')
        )
        if row['month']
    }
    all_months = sorted(set(monthly_orders.keys()) | set(monthly_doors.keys()))
    trend_chart = {
        'labels': all_months,
        'orders': [monthly_orders.get(m, 0) for m in all_months],
        'doors': [monthly_doors.get(m, 0) for m in all_months],
    }

    # גרף 2: התפלגות דלתות לפי סדרות (Series)
    series_rows = list(
        items_qs.values('group__product__series__name')
        .annotate(doors=Count('id'))
        .order_by('-doors')
    )
    series_chart = {
        'labels': [r['group__product__series__name'] or 'ללא סדרה' for r in series_rows],
        'values': [r['doors'] for r in series_rows],
    }

    # גרף 3: התפלגות דלתות לפי משפחת מוצרים (ProductType)
    type_rows = list(
        items_qs.values('group__product__product_family__product_type__name')
        .annotate(doors=Count('id'))
        .order_by('-doors')
    )
    types_chart = {
        'labels': [r['group__product__product_family__product_type__name'] or 'אחר' for r in type_rows],
        'values': [r['doors'] for r in type_rows],
    }

    # גרף 4: עומס נוכחי בזמן אמת לפי תחנות ייצור (PENDING)
    backlog_qs = (
        ItemStationProgress.objects.filter(
            status__in=[StationStatus.PENDING, StationStatus.IN_PROGRESS],
            station__active=True,
        )
        .exclude(item__state=OrderItem.ItemState.CANCELED)
        .exclude(item__group__production_state=OrderItemsGroup.ProductionState.CANCELED)
        .exclude(item__group__order__status__in=ACTIVE_ORDER_EXCLUDE_STATUSES)
        .values('station__name', 'station__order')
        .annotate(pending_doors=Count('id'))
        .order_by('station__order', 'station__name')
    )
    stations_chart = {
        'labels': [r['station__name'] for r in backlog_qs],
        'values': [r['pending_doors'] for r in backlog_qs],
    }

    # טבלה 1: 10 הדגמים הנמכרים ביותר (ProductFamily)
    top_families_raw = list(
        items_qs.values('group__product__product_family__name', 'group__product__product_family__code')
        .annotate(doors=Count('id'), orders_cnt=Count('group__order_id', distinct=True))
        .order_by('-doors')[:10]
    )
    top_families = [
        {
            'name': r['group__product__product_family__name'] or 'לא מוגדר',
            'code': r['group__product__product_family__code'] or '-',
            'doors': r['doors'],
            'orders_cnt': r['orders_cnt'],
            'share_pct': round((r['doors'] / total_doors) * 100, 1) if total_doors else 0,
        }
        for r in top_families_raw
    ]

    # טבלה 2: 10 הלקוחות המובילים
    top_customers_raw = list(
        items_qs.exclude(group__order__customer__isnull=True)
        .exclude(group__order__customer='')
        .values('group__order__customer')
        .annotate(doors=Count('id'), orders_cnt=Count('group__order_id', distinct=True))
        .order_by('-doors')[:10]
    )
    top_customers = [
        {
            'customer': r['group__order__customer'],
            'doors': r['doors'],
            'orders_cnt': r['orders_cnt'],
        }
        for r in top_customers_raw
    ]

    # פילוח סטטוסים נוכחי של כל ההזמנות הפעילות במפעל
    status_labels = dict(OrderStatus.choices)
    status_breakdown = [
        {
            'code': r['status'],
            'label': status_labels.get(r['status'], r['status']),
            'count': r['cnt'],
        }
        for r in (
            Order.objects.exclude(status__in=ACTIVE_ORDER_EXCLUDE_STATUSES)
            .values('status')
            .annotate(cnt=Count('id'))
            .order_by('-cnt')
        )
    ]

    context = {
        'period': period,
        'start_date': start_date,
        'kpi': {
            'total_orders': total_orders,
            'completed_orders': completed_orders,
            'total_doors': total_doors,
            'avg_doors_per_order': avg_doors_per_order,
            'on_time_pct': on_time_pct,
            'overdue_now': overdue_now,
            'completed_scans': completed_scans,
        },
        'trend_chart': trend_chart,
        'series_chart': series_chart,
        'types_chart': types_chart,
        'stations_chart': stations_chart,
        'top_families': top_families,
        'top_customers': top_customers,
        'status_breakdown': status_breakdown,
    }
    return render(request, 'production/analytics_dashboard.html', context)


@login_required
def pre_production_queue_view(request):
    """Queue of pre-production orders (PENDING_APPROVAL and NEW) with 2-working-day SLA tracking."""
    today = timezone.localdate()
    stage = (request.GET.get('stage') or 'pending_approval').strip().lower()
    if stage not in ('pending_approval', 'new'):
        stage = 'pending_approval'

    # Passed to the template as initial state for instant client-side filtering.
    only_overdue = request.GET.get('only_overdue') in ('1', 'true', 'on')
    search_q = (request.GET.get('q') or '').strip()

    orders_qs = (
        Order.objects.filter(status__in=(OrderStatus.PENDING_APPROVAL, OrderStatus.NEW))
        .annotate(
            active_doors=Count(
                'groups__items',
                filter=Q(groups__items__state=OrderItem.ItemState.ACTIVE)
                       & ~Q(groups__production_state=OrderItemsGroup.ProductionState.CANCELED),
                distinct=True,
            ),
            groups_count=Count(
                'groups',
                filter=~Q(groups__production_state=OrderItemsGroup.ProductionState.CANCELED),
                distinct=True,
            ),
        )
        .order_by('created_at', 'id')
    )

    kpi = {
        'pending_total': 0,
        'pending_overdue': 0,
        'new_total': 0,
        'new_overdue': 0,
    }
    rows = []

    target_status = (
        OrderStatus.PENDING_APPROVAL if stage == 'pending_approval' else OrderStatus.NEW
    )

    for order in orders_qs:
        is_pending = order.status == OrderStatus.PENDING_APPROVAL
        ref_dt = (
            (order.returned_at or order.created_at)
            if is_pending
            else (order.approved_at or order.created_at)
        )
        base_date = timezone.localdate(ref_dt)
        deadline = add_israeli_working_days(base_date, PRE_PRODUCTION_SLA_DAYS)
        days_diff = (deadline - today).days
        is_overdue = days_diff < 0

        if is_pending:
            kpi['pending_total'] += 1
            if is_overdue:
                kpi['pending_overdue'] += 1
        else:
            kpi['new_total'] += 1
            if is_overdue:
                kpi['new_overdue'] += 1

        if order.status != target_status:
            continue

        if is_overdue:
            days_late = abs(days_diff)
            sla_label = f'באיחור {days_late} ימים' if days_late > 1 else 'באיחור יום אחד'
            severity = 'danger'
        elif days_diff == 0:
            sla_label = 'יעד היום'
            severity = 'warning'
        else:
            sla_label = f'נותרו {days_diff} ימים'
            severity = 'success'

        rows.append({
            'order': order,
            'base_date': base_date,
            'deadline': deadline,
            'days_diff': days_diff,
            'is_overdue': is_overdue,
            'sla_label': sla_label,
            'severity': severity,
            'active_doors': order.active_doors or 0,
            'groups_count': order.groups_count or 0,
            'order_url': _order_detail_url(order.id),
            'approve_url': _safe_reverse(('order-approve',), args=[order.id]),
            'return_reason': order.return_reason,
            'return_url': _safe_reverse(('order-return-to-pending',), args=[order.id]),
        })

    rows.sort(key=lambda r: (not r['is_overdue'], r['deadline'], r['order'].id))

    context = {
        'today': today,
        'stage': stage,
        'only_overdue': only_overdue,
        'search_q': search_q,
        'sla_days': PRE_PRODUCTION_SLA_DAYS,
        'kpi': kpi,
        'rows': rows,
    }
    return render(request, 'production/pre_production_queue.html', context)

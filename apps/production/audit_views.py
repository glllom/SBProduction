from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render

from apps.orders.models import Order
from .audit_service import OrderAuditService


def _require_admin(user) -> None:
    is_admin = bool(
        user.is_superuser
        or user.is_staff
        or getattr(user, 'is_admin_user', False)
        or getattr(user, 'role', None) == 'ADMIN'
    )
    if not is_admin:
        raise PermissionDenied("גישה להיסטוריית שינויים מותרת למנהל מערכת בלבד.")


@login_required
def order_audit_list(request):
    """Список заказов с историей изменений + быстрый поиск по номеру заказа/клиенту."""
    _require_admin(request.user)

    query = (request.GET.get('q') or '').strip()
    only_post_prod = request.GET.get('post_prod') == '1'

    # Если ввели точный номер заказа — сразу открываем его хронологию
    if query:
        exact_order = Order.objects.filter(order_number__iexact=query).first()
        if exact_order:
            return redirect('production:order-audit-detail', pk=exact_order.pk)

    orders_overview = OrderAuditService.get_orders_overview(
        query=query,
        only_post_production=only_post_prod,
    )

    return render(request, 'production/audit/order_audit_list.html', {
        'query': query,
        'only_post_prod': only_post_prod,
        'orders_overview': orders_overview,
    })


@login_required
def order_audit_detail(request, pk):
    """Детальная хронология изменений и пересчётов конкретного заказа."""
    _require_admin(request.user)

    order = get_object_or_404(Order, pk=pk)
    ctx = OrderAuditService.build_order_timeline(order)

    # По умолчанию — хронологически (от создания к последним правкам); можно перевернуть
    reverse_order = request.GET.get('sort') == 'desc'
    if reverse_order:
        ctx['timeline'] = list(reversed(ctx['timeline']))
    ctx['reverse_order'] = reverse_order

    return render(request, 'production/audit/order_audit_detail.html', ctx)

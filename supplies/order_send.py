"""Масова відправка вибраних замовлень.

Як і у видаленні (order_delete.py), вікно пояснює, що станеться, а браузер надсилає
окремий запит на кожне замовлення: видно результат кожного, і помилка в одному не чіпає решти.
"""
import logging

from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from .models import Order
from .np_waybills import has_waybill
from .order_delete import staff_only
from .views import update_order_status_core

logger = logging.getLogger(__name__)


@staff_only
@require_GET
def order_send_modal(request):
    """Вікно з поясненням: ?ids=1,2,3"""
    ids = [pk for pk in request.GET.get('ids', '').split(',') if pk.isascii() and pk.isdecimal() and len(pk) < 10]
    if not ids:
        return HttpResponseBadRequest()
    orders = (Order.objects.filter(pk__in=ids, isComplete=False).select_related('place__city_ref').order_by('-id')
              .prefetch_related('npdeliverycreateddetailinfo_set', 'statusnpparselfromdoucmentid_set'))
    rows = [{'order': order, 'waybills': order.waybills()} for order in orders]
    return render(request, 'partials/orders/order_send_modal_body.html', {
        'rows': rows,
        'without_waybill': sum(not has_waybill(row['order']) for row in rows),
        'not_handed_over': any(w.status_code in ('', '1') for row in rows for w in row['waybills']),
    })


@staff_only
@require_POST
def order_send(request, order_id):
    """Те саме, що кнопка «Відправити» на картці. 409 — не вдалося лише це замовлення."""
    if not Order.objects.filter(pk=order_id, isComplete=False).exists():
        return JsonResponse({'error': 'Замовлення вже відправлено, об\'єднано або видалено.'}, status=409)
    try:
        update_order_status_core(order_id, request.user)
    except (ValueError, Order.DoesNotExist) as error:
        logger.warning('bulk send, order %s: %s', order_id, error)
        return JsonResponse({'error': str(error)}, status=409)
    return JsonResponse({'success': True})

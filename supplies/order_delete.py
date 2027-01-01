"""Видалення замовлень і їхніх накладних НП: одне вікно для списку замовлень і деталей.

Вікно показує, що саме буде видалено, а браузер надсилає запити по одному замовленню:
відповідь НП може тривати довго, і так видно результат кожного.
"""
from functools import wraps

from django.db import transaction
from django.db.models import F
from django.db.models.functions import Greatest
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from .access import team_only
from .models import Order, Supply, SupplyInBookedOrder
from .np_address import NP_UNAVAILABLE
from .np_waybills import delete_order_waybills, delete_waybill


def _staff_only(view_func):
    """Ті самі права, що й у кнопки видалення: лише адміністратори."""
    @team_only
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_staff:
            raise Http404
        return view_func(request, *args, **kwargs)
    return wrapper


def delete_order(order):
    """Видалити незакрите замовлення з усіма накладними. Повертає текст помилки або ''."""
    # спершу накладні: без замовлення їх уже не було б звідки видалити
    errors = delete_order_waybills(order)
    if errors:
        return 'Замовлення не видалено, бо лишилися накладні. ' + ' '.join(errors)
    with transaction.atomic():
        locked = Order.objects.select_for_update().filter(pk=order.pk).first()
        if locked is None:
            return ''
        if locked.isComplete:
            return 'Замовлення не видалено: його щойно відправили.'
        if locked.npdeliverycreateddetailinfo_set.exists():
            return 'Замовлення не видалено: для нього щойно створили нову накладну.'
        # товар повертається туди, звідки його взяли: у бронь або у вільний залишок
        for line in locked.supplyinorder_set.all():
            if line.supply_in_booked_order_id:
                source = SupplyInBookedOrder.objects.filter(pk=line.supply_in_booked_order_id)
            else:
                source = Supply.objects.filter(pk=line.supply_id)
            source.update(countOnHold=Greatest(F('countOnHold') - (line.count_in_order or 0), 0))
        locked.delete()
    return ''


def _answer(error):
    if not error:
        return JsonResponse({'success': True})
    # 503 — НП не відповідає: решту замовлень пробувати немає сенсу
    return JsonResponse({'error': error}, status=503 if NP_UNAVAILABLE in error else 409)


@_staff_only
@require_GET
def order_delete_modal(request):
    """Вікно з попередженням: ?what=orders|waybills&ids=1,2,3"""
    what = request.GET.get('what')
    ids = [pk for pk in request.GET.get('ids', '').split(',') if pk.isdecimal()]
    if what not in ('orders', 'waybills') or not ids:
        return HttpResponseBadRequest()
    orders = (Order.objects.filter(pk__in=ids, isComplete=False).select_related('place__city_ref').order_by('-id')
              .prefetch_related('npdeliverycreateddetailinfo_set', 'statusnpparselfromdoucmentid_set'))
    rows = []
    for order in orders:
        waybills = order.waybills()
        deletable = [waybill for waybill in waybills if waybill.is_deletable]
        if what == 'orders':
            allowed = all(waybill.is_deletable or waybill.is_gone for waybill in waybills)
        else:
            allowed = bool(deletable)
        rows.append({'order': order, 'waybills': waybills, 'allowed': allowed, 'deletable_count': len(deletable)})
    allowed_rows = [row for row in rows if row['allowed']]
    return render(request, 'partials/orders/order_delete_modal_body.html', {
        'what': what,
        'rows': rows,
        'order_count': len(allowed_rows),
        'waybill_count': sum(row['deletable_count'] for row in allowed_rows),
        'skipped_count': len(rows) - len(allowed_rows),
    })


@_staff_only
@require_POST
def order_delete(request, order_id):
    order = Order.objects.filter(pk=order_id).first()
    if order is None:
        return _answer('')   # уже видалено — мета досягнута
    if order.isComplete:
        return _answer('Відправлене замовлення видалити не можна.')
    return _answer(delete_order(order))


@_staff_only
@require_POST
def order_waybills_delete(request, order_id):
    """Видалити накладні замовлення, які ще можна видалити. Прийняті НП лишаються."""
    order = Order.objects.filter(pk=order_id, isComplete=False).first()
    errors = []
    for waybill in order.waybills() if order else []:
        if waybill.is_deletable and (error := delete_waybill(waybill)):
            errors.append(f'№{waybill.document_id}: {error}')
            if error == NP_UNAVAILABLE:
                break
    return _answer('Не видалено ' + ' '.join(errors) if errors else '')

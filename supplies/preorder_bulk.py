"""Дії для вибраних передзамовлень: закрити, замовити у виробника, повернути з архіву.

Кожну дію спершу пояснює вікно. Закриття, як і відправка (order_send.py), іде окремим
запитом на кожне передзамовлення: видно результат кожного, і помилка в одному не чіпає решти.
"""
from collections import defaultdict
from functools import wraps

from django.db import OperationalError, transaction
from django.db.models import Exists, F, OuterRef
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from .access import team_only
from .booked_flow.release import drop_empty_booked_carts, release_booking
from .excel_sheets.excel_views import generate_list_of_xls_from_preorders_list
from .models import Order, PreOrder, Supply, SupplyInBookedOrder, SupplyInOrder, SupplyInPreorder


def bulk_allowed(user):
    return user.is_staff or user.groups.filter(name='admin').exists()


def _bulk_only(view_func):
    @team_only
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not bulk_allowed(request.user):
            raise Http404
        return view_func(request, *args, **kwargs)
    return wrapper


def clean_ids(values):
    return [pk for pk in values if pk.isascii() and pk.isdecimal() and len(pk) < 10]


def with_debt(queryset):
    """Додає has_debt: чи лишилося що поставити."""
    return queryset.annotate(has_debt=Exists(SupplyInPreorder.objects.filter(
        supply_for_order=OuterRef('pk'), count_in_order__gt=F('count_in_order_current'))))


def _selected(ids):
    return PreOrder.objects.filter(pk__in=ids, isClosed=False).select_related('place__city_ref').order_by('-id')


def _unsent_orders(ids):
    """{передзамовлення: номери невідправлених замовлень}; зв'язок буває і в замовленні, і лише в рядках."""
    found = defaultdict(set)
    for pairs in (
        Order.objects.filter(for_preorder__in=ids, isComplete=False).values_list('for_preorder', 'pk'),
        Order.related_preorders.through.objects.filter(
            preorder__in=ids, order__isComplete=False).values_list('preorder', 'order'),
        SupplyInOrder.objects.filter(
            supply_in_preorder__supply_for_order__in=ids, supply_for_order__isComplete=False,
        ).values_list('supply_in_preorder__supply_for_order', 'supply_for_order'),
    ):
        for preorder, order in pairs:
            found[preorder].add(order)
    return found


@_bulk_only
@require_GET
def preorder_close_modal(request):
    """Вікно з поясненням: ?ids=1,2,3"""
    ids = clean_ids(request.GET.get('ids', '').split(','))
    if not ids:
        return HttpResponseBadRequest()
    preorders = list(_selected(ids))
    debts, booked, in_orders = defaultdict(int), defaultdict(int), defaultdict(int)
    for preorder, ordered, delivered in SupplyInPreorder.objects.filter(supply_for_order__in=ids).values_list(
            'supply_for_order', 'count_in_order', 'count_in_order_current'):
        debts[preorder] += max((ordered or 0) - (delivered or 0), 0)
    for preorder, count, on_hold in SupplyInBookedOrder.objects.filter(
            supply_in_preorder__supply_for_order__in=ids).values_list(
            'supply_in_preorder__supply_for_order', 'count_in_order', 'countOnHold'):
        booked[preorder] += max((count or 0) - (on_hold or 0), 0)
    orders = _unsent_orders(ids)
    rows = [{
        'preorder': preorder,
        'debt': debts[preorder.pk],
        'booked': booked[preorder.pk],
        'orders': sorted(orders[preorder.pk]),
        'forming': preorder.state_of_delivery == 'awaiting_from_customer',
    } for preorder in preorders]
    return render(request, 'partials/preorders/preorder_close_modal_body.html', {
        'rows': rows,
        'debt_count': sum(row['debt'] > 0 for row in rows),
        'forming_count': sum(row['forming'] for row in rows),
        'booked_total': sum(row['booked'] for row in rows),
        'has_orders': any(row['orders'] for row in rows),
    })


def close_preorder(order_id):
    """Закриває передзамовлення і знімає його бронь. Повертає (звільнено штук, текст помилки)."""
    with transaction.atomic():
        bookings = SupplyInBookedOrder.objects.filter(supply_in_preorder__supply_for_order=order_id)
        # той самий порядок блокувань, що й у відправці: партії, бронь, передзамовлення
        list(Supply.objects.select_for_update(of=('self',)).filter(
            pk__in=list(bookings.values_list('supply_id', flat=True))).order_by('pk'))
        locked = list(bookings.select_for_update(of=('self',)).order_by('pk'))
        preorder = PreOrder.objects.select_for_update().filter(pk=order_id, isClosed=False).first()
        if preorder is None:
            return 0, 'Передзамовлення вже закрито або видалено.'
        released = sum(release_booking(booked) for booked in locked)
        for place_id in {booked.supply_for_place_id for booked in locked}:
            drop_empty_booked_carts(place_id)
        preorder.archive('Complete' if preorder.state_of_delivery == 'Complete' else 'Complete_Handle')
    return released, ''


@_bulk_only
@require_POST
def preorder_close(request, order_id):
    """409 — не вдалося лише це передзамовлення."""
    try:
        released, error = close_preorder(order_id)
    except OperationalError:   # взаємне блокування з відправкою; нічого не змінено
        released, error = 0, 'Ці товари саме змінює хтось інший. Спробуйте ще раз.'
    if error:
        return JsonResponse({'error': error}, status=409)
    return JsonResponse({'released': released})


@_bulk_only
@require_GET
def preorder_order_modal(request):
    """Вікно перед «Excel і Замовлено у виробника»: кому зміниться статус."""
    ids = clean_ids(request.GET.get('ids', '').split(','))
    if not ids:
        return HttpResponseBadRequest()
    rows = list(_selected(ids))
    return render(request, 'partials/preorders/preorder_order_modal_body.html', {
        'rows': rows,
        'change_count': sum(row.state_of_delivery == 'accepted_by_customer' for row in rows),
        'forming_count': sum(row.state_of_delivery == 'awaiting_from_customer' for row in rows),
    })


@_bulk_only
@require_POST
def preorder_order_excel(request):
    """Спершу файл, потім статуси: якщо файл не створиться, статуси лишаться як були."""
    preorders = _selected(clean_ids(request.POST.getlist('ids')))
    ids = [preorder.pk for preorder in preorders]
    if not ids:
        return JsonResponse({'error': 'Цих передзамовлень уже немає або їх закрили. Оновіть сторінку.'}, status=409)
    accepted = [preorder.pk for preorder in preorders if preorder.state_of_delivery == 'accepted_by_customer']
    response = generate_list_of_xls_from_preorders_list(ids)
    PreOrder.objects.filter(pk__in=accepted, state_of_delivery='accepted_by_customer', isClosed=False).update(
        state_of_delivery='Awaiting')
    return response


@_bulk_only
@require_POST
@transaction.atomic
def preorder_reopen(request, order_id):
    """Повертає з архіву. Стан — за тим, що вже поставлено; знята бронь не відновлюється."""
    preorder = PreOrder.objects.select_for_update().filter(pk=order_id, isClosed=True).first()
    if preorder is None:
        return JsonResponse({'error': 'Передзамовлення вже в роботі або видалене. Оновіть сторінку.'}, status=409)
    lines = list(preorder.supplyinpreorder_set.select_for_update())
    if not any(line.can_decrement for line in lines):
        return JsonResponse({'error': 'Усі товари вже поставлено, повертати в роботу нічого.'}, status=409)
    for line in lines:
        before = line.state_of_delivery
        if line.recalculate_state_of_delivery() != before:
            line.save(update_fields=['state_of_delivery'])
    if any(line.delivered_count for line in lines):
        preorder.state_of_delivery = 'Partial'
    elif preorder.dateSent:
        preorder.state_of_delivery = 'accepted_by_customer'
    else:   # замовник так і не підтвердив
        preorder.state_of_delivery = 'awaiting_from_customer'
        preorder.isComplete = False
    preorder.isClosed = False
    preorder.save(update_fields=['state_of_delivery', 'isClosed', 'isComplete'])
    return JsonResponse({'success': True})

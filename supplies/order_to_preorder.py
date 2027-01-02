"""Прив'язка наявного замовлення до незавершеного передзамовлення його організації.

Зв'язуються лише товари замовлення (ще без зв'язку), які за передзамовленням ще треба поставити.
Відкрите замовлення зарахується під час відправки, уже відправлене — одразу.
"""
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import render

from .access import team_only
from .models import Order

LINKABLE_STATES = ('accepted_by_customer', 'Awaiting', 'Partial')


def _obstacle(order):
    """Чому замовлення не можна прив'язати; '' — можна."""
    if order.place_id is None:
        return 'У замовленні не вказано організацію, тож передзамовлень для нього немає.'
    linked = {order.for_preorder_id, *order.related_preorders.values_list('pk', flat=True)} - {None}
    if linked:
        return 'Замовлення вже прив\'язане до передзамовлення ' + ', '.join(f'№{pk}' for pk in sorted(linked)) + '. Оновіть сторінку.'
    return ''


def _unlinked_lines(order):
    return list(order.supplyinorder_set.filter(
        supply_in_preorder=None, generalSupply__isnull=False, count_in_order__gt=0).order_by('id'))


def matching_lines(preorder_lines, wanted):
    """{id товару: рядок передзамовлення} для товарів із wanted, які за ним ще треба поставити.

    Товар, що чекає поставки у двох рядках, звʼязувати нема з чим.
    """
    found = {}
    for line in preorder_lines:
        if line.generalSupply_id in wanted and (line.count_in_order or 0) > line.delivered_count:
            found.setdefault(line.generalSupply_id, []).append(line)
    return {general: same[0] for general, same in found.items() if len(same) == 1}


def _choices(order):
    """Незавершені передзамовлення; ті, з якими є спільні товари, — першими."""
    goods = {line.generalSupply_id for line in _unlinked_lines(order)}
    preorders = list(order.place.preorder_set.filter(state_of_delivery__in=LINKABLE_STATES)
                     .prefetch_related('supplyinpreorder_set').order_by('-id'))
    for preorder in preorders:
        preorder.common_count = len(matching_lines(preorder.supplyinpreorder_set.all(), goods))
    return sorted(preorders, key=lambda preorder: not preorder.common_count)


def _link(order, preorder_id):
    """Викликати в транзакції із заблокованим замовленням. Повертає текст помилки або ''."""
    obstacle = _obstacle(order)
    if obstacle:
        return obstacle
    preorder = (order.place.preorder_set.select_for_update().filter(
        pk=preorder_id, state_of_delivery__in=LINKABLE_STATES).first() if preorder_id.isdecimal() else None)
    if preorder is None:
        return 'Виберіть передзамовлення зі списку.'
    lines = _unlinked_lines(order)
    matching = matching_lines(
        preorder.supplyinpreorder_set.select_for_update().order_by('id'), {line.generalSupply_id for line in lines})
    if not matching:
        return f'У передзамовленні №{preorder.pk} немає товарів із цього замовлення, які ще треба поставити.'

    order.for_preorder = preorder
    order.save(update_fields=['for_preorder'])
    for line in lines:
        target = matching.get(line.generalSupply_id)
        if target is None:
            continue
        line.supply_in_preorder = target
        line.save(update_fields=['supply_in_preorder'])
        if order.isComplete:
            target.count_in_order_current = target.delivered_count + line.count_in_order
            target.recalculate_state_of_delivery()
            target.save(update_fields=['count_in_order_current', 'state_of_delivery'])
    if order.isComplete:
        preorder.update_order_state_of_delivery_status()
    return ''


@team_only
def order_add_to_preorder(request, order_id):
    if request.method == 'POST':
        with transaction.atomic():
            # відправка теж блокує замовлення, тож одна дія бачить результат іншої
            order = Order.objects.select_for_update().filter(pk=order_id).first()
            if order is None:
                raise Http404
            error = _link(order, request.POST.get('selectedPreorder') or '')
        return JsonResponse({'error': error}, status=409) if error else JsonResponse({'success': True})

    order = Order.objects.select_related('place').filter(pk=order_id).first()
    if order is None:
        raise Http404
    obstacle = _obstacle(order)
    preorders = [] if obstacle else _choices(order)
    return render(request, 'supplies/orders/order_add_to_preorder.html', {
        'order': order, 'obstacle': obstacle, 'preorders': preorders,
        'has_common': any(preorder.common_count for preorder in preorders),
    })

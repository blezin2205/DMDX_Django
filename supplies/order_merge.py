"""Об'єднання відкритих замовлень однієї організації в одне.

Товар не перераховується на складі: резерви лишаються тими самими, бо сума кількостей не змінюється.
Однакові рядки складаються; різні партії, броні й рядки передзамовлень лишаються окремими,
бо під час відправки кожен рядок зменшує саме свою партію, бронь і передзамовлення.
"""
from collections import Counter

from django.db import transaction

from .models import Order, SupplyInOrder

COMMENT_MAX = Order._meta.get_field('comment').max_length


def can_merge(orders):
    """Чи є серед замовлень (queryset) що об'єднувати: від цього залежить показ кнопок.

    Задовгі коментарі кнопку не ховають: причину пояснить повідомлення, і її можна виправити.
    """
    orders = orders.filter(isComplete=False, place__isnull=False).prefetch_related(
        'npdeliverycreateddetailinfo_set', 'statusnpparselfromdoucmentid_set')
    places = Counter(order.place_id for order in orders if not _is_handed_over(order))
    return any(count > 1 for count in places.values())


def merge_orders(order_ids, user):
    """Повертає (нові замовлення, причини пропуску). Помилка посередині скасовує все."""
    order_ids = {int(pk) for pk in order_ids if str(pk).isdecimal()}
    with transaction.atomic():
        # блокування: паралельне об'єднання або відправка дочекаються нас і побачать уже новий стан
        orders = list(Order.objects.select_for_update().filter(pk__in=order_ids, isComplete=False).order_by('id'))
        skipped = []
        gone = sorted(order_ids - {order.pk for order in orders})
        if gone:
            skipped.append(f'{_numbers(gone)}: вже відправлено, об\'єднано або видалено.')

        groups = {}
        for order in orders:
            groups.setdefault(order.place_id, []).append(order)
        without_place = groups.pop(None, None)
        if without_place:
            skipped.append(f'{_numbers(o.pk for o in without_place)}: не вказано організацію.')

        merged = []
        for group in groups.values():
            if len(group) < 2:
                continue
            accepted = [order for order in group if _is_handed_over(order)]
            if accepted:
                # інакше закриття за статусом НП списало б і ще не відправлений товар
                skipped.append(f'{_numbers(o.pk for o in accepted)}: посилку вже прийняла Нова Пошта.')
                group = [order for order in group if order not in accepted]
                if len(group) < 2:
                    continue
            comment = '\n'.join(text for order in group if (text := (order.comment or '').strip()))
            if len(comment) > COMMENT_MAX:
                skipped.append(f'{_numbers(o.pk for o in group)}: коментарі разом довші за {COMMENT_MAX} символів '
                               f'({len(comment)}). Скоротіть їх і повторіть.')
                continue
            merged.append(_merge_group(group, comment, user))
    return merged, skipped


def _numbers(ids):
    return ', '.join(f'№{pk}' for pk in ids)


def _is_handed_over(order):
    """НП прийняла хоча б одну накладну: та сама межа, за якою вечірнє завдання закриває замовлення."""
    return any(w.status_code.isdigit() and int(w.status_code) > 3 for w in order.waybills())


def _author(orders, user):
    """Якщо всі замовлення створив той самий клієнт, він лишається автором."""
    first = orders[0].userCreated
    same = first and all(order.userCreated_id == first.pk for order in orders)
    return first if same and first.isClient() else user


def _line_key(line):
    key = (line.supply_id, line.supply_in_preorder_id, line.supply_in_booked_order_id)
    if line.supply_id:
        return key
    # партію видалили зі складу: розрізняємо за тим, що збереглося в самому рядку
    return key + (line.generalSupply_id, line.lot, line.date_expired, line.internalName, line.internalRef)


def _merge_group(orders, comment, user):
    dates = [order.dateToSend for order in orders if order.dateToSend]
    new = Order.objects.create(
        userCreated=_author(orders, user),
        place=orders[0].place,
        comment=comment,
        isMerged=True,
        isPinned=any(order.isPinned for order in orders),
        dateToSend=min(dates, default=None),
        documentsId=[document for order in orders for document in order.documentsId or []],
    )
    for order in orders:
        order.npdeliverycreateddetailinfo_set.update(for_order=new)
        order.statusnpparselfromdoucmentid_set.update(for_order=new)
        new.related_preorders.add(*order.related_preorders.all())
        if order.for_preorder:
            new.related_preorders.add(order.for_preorder)

    lines = {}
    for line in SupplyInOrder.objects.select_for_update().filter(supply_for_order__in=orders).order_by('id'):
        same = lines.setdefault(_line_key(line), line)
        if same is not line:
            same.count_in_order = (same.count_in_order or 0) + (line.count_in_order or 0)
    for line in lines.values():
        line.pk = None
        line._state.adding = True
        line.supply_for_order = new
    SupplyInOrder.objects.bulk_create(lines.values())

    Order.objects.filter(pk__in=[order.pk for order in orders]).delete()
    return new

"""Замовлення з передзамовлення або кошика броні, бронювання: порівняння зі складом і створення.

Сторінка показує, скільки ще треба поставити за кожним рядком передзамовлення, що є на
складі, що вже заброньовано саме для нього і що вже лежить у замовленнях.
"""
from django.db.models import Prefetch
from django.utils import timezone

from .access import visible_to
from .models import BookedOrderInCart, Order, Supply, SupplyInBookedOrder, SupplyInOrder
from .order_to_preorder import matching_lines

ORDER_COMMENT_MAX = Order._meta.get_field('comment').max_length


def clean_comment(text):
    """Коментар без зайвих країв; перенос рядка з браузера (CRLF) рахується за один символ."""
    return (text or '').replace('\r\n', '\n').replace('\r', '\n').strip()


class GenerateOrderError(Exception):
    """Зрозуміле користувачеві пояснення, чому нічого не створено."""


def _free_on_stock(supply):
    return max((supply.count or 0) - (supply.countOnHold or 0), 0)


def _free_in_booking(booked):
    """Скільки з бронювання ще не лежить у замовленнях."""
    return max((booked.count_in_order or 0) - (booked.countOnHold or 0), 0)


def build_rows(preorder, posted=None):
    """Рядки таблиці. posted — request.POST після помилки, щоб не загубити вибір."""
    checked = set(posted.getlist('flexCheckDefault')) if posted else set()
    checked_booked = set(posted.getlist('booked_items_id')) if posted else set()
    counts = dict(zip(posted.getlist('count_list_id'), posted.getlist('count_list'))) if posted else {}
    today = timezone.localdate()

    lines = preorder.supplyinpreorder_set.select_related('generalSupply__category').prefetch_related(
        Prefetch('generalSupply__general', queryset=Supply.objects.order_by('expiredDate', 'id')),
        'supplyinbookedorder_set',
        Prefetch('supplyinorder_set', queryset=SupplyInOrder.objects.select_related('supply_for_order').order_by('id')),
    ).order_by('id')

    rows = []
    for line in lines:
        ordered = line.count_in_order or 0
        delivered = line.count_in_order_current or 0
        debt = max(ordered - delivered, 0)
        booked = list(line.supplyinbookedorder_set.all())
        booked_total = sum(b.count_in_order or 0 for b in booked)
        booked_free = sum(_free_in_booking(b) for b in booked)
        in_orders = list(line.supplyinorder_set.all())
        # Товар із броні цього рядка вже враховано в booked_total, тож тут лише решта.
        own_bookings = {b.id for b in booked}
        in_open_orders = sum(
            i.count_in_order or 0 for i in in_orders
            if i.supply_for_order and not i.supply_for_order.isComplete and i.supply_in_booked_order_id not in own_bookings
        )
        to_pick = max(debt - booked_total, 0)  # без цього вибір зі складу не пропонується
        left = max(to_pick - in_open_orders, 0)

        lots = []
        is_done = line.state_of_delivery == 'Complete'
        for supply in (line.generalSupply.general.all() if line.generalSupply else []):
            free = _free_on_stock(supply)
            key = str(supply.id)
            expired = supply.expiredDate
            lots.append({
                'supply': supply,
                'free': free,
                'can_pick': free > 0 and to_pick > 0 and not is_done,
                'suggest': min(left, free),
                'value': counts.get(key, min(left, free)),
                'checked': key in checked,
                'expiry': '' if not expired else 'expired' if expired < today else 'today' if expired == today else 'good',
            })

        if is_done or not debt:
            group = 'done'
        elif booked_free or (left and any(lot['can_pick'] for lot in lots)):
            group = 'pick'
        elif not left:
            group = 'placed'  # усе, що треба, вже у відкритих замовленнях
        else:
            group = 'wait'
        rows.append({
            'line': line, 'ordered': ordered, 'delivered': delivered, 'debt': debt,
            'booked_total': booked_total, 'booked_free': booked_free,
            'booked_checked': str(line.id) in checked_booked,
            'in_orders': in_orders, 'in_open_orders': in_open_orders,
            'left': left, 'lots': lots,
            'group': group,
            'state': 'done' if group == 'done' else 'partial' if delivered else 'debt',
        })
    return rows


def _picked_from_stock(preorder, data):
    """[(партія, кількість, рядок передзамовлення)] — перевірене й заблоковане до кінця транзакції."""
    counts = dict(zip(data.getlist('count_list_id'), data.getlist('count_list')))
    ids = [i for i in dict.fromkeys(data.getlist('flexCheckDefault')) if i.isdecimal()]
    supplies = {
        str(s.id): s for s in
        Supply.objects.select_for_update(of=('self',)).select_related('general_supply').filter(id__in=ids).order_by('id')
    }
    lines = {}
    for line in preorder.supplyinpreorder_set.order_by('id'):
        lines.setdefault(line.generalSupply_id, line)

    picked = []
    for pk in ids:
        supply = supplies.get(pk)
        if supply is None:
            raise GenerateOrderError('Однієї з вибраних партій уже немає на складі. Перевірте вибір.')
        title = f'{supply.general_supply.name if supply.general_supply else supply.name}, LOT {supply.supplyLot or "—"}'
        line = lines.get(supply.general_supply_id)
        if line is None or supply.general_supply_id is None:
            raise GenerateOrderError(f'{title}: цього товару немає в передзамовленні.')
        raw = (counts.get(pk) or '').strip()
        if not raw.isdecimal() or int(raw) == 0:
            raise GenerateOrderError(f'{title}: вкажіть кількість більше нуля.')
        free = _free_on_stock(supply)
        if int(raw) > free:
            raise GenerateOrderError(f'{title}: доступно {free}, а вибрано {int(raw)}. Залишок міг змінитися.')
        picked.append((supply, int(raw), line))
    return picked


def _picked_from_booking(preorder, data):
    """[(бронювання, кількість, рядок передзамовлення)] для позначених рядків."""
    ids = [i for i in data.getlist('booked_items_id') if i.isdecimal()]
    lines = {line.id: line for line in preorder.supplyinpreorder_set.select_related('generalSupply').filter(id__in=ids)}
    bookings = (
        SupplyInBookedOrder.objects.select_for_update(of=('self',))
        .select_related('supply__general_supply')
        .filter(supply_in_preorder_id__in=lines, supply__isnull=False).order_by('id')
    )
    picked = [(b, _free_in_booking(b), lines[b.supply_in_preorder_id]) for b in bookings if _free_in_booking(b)]
    taken = {line.id for _, _, line in picked}
    for pk, line in lines.items():
        if pk not in taken:
            raise GenerateOrderError(f'{line.generalSupply}: заброньований товар уже додано до замовлення.')
    return picked


def _add_line(order, line, supply, count, *, booked=None):
    """Додає товар; якщо такий самий уже є в замовленні — збільшує кількість.

    Товар зі складу й товар із броні лишаються окремими рядками: під час відправки й
    видалення бронювання зменшується на кількість саме свого рядка.
    """
    same = order.supplyinorder_set.filter(
        supply=supply, supply_in_preorder=line, supply_in_booked_order=booked).first()
    if same:
        same.count_in_order = (same.count_in_order or 0) + count
        same.save(update_fields=['count_in_order'])
        return
    SupplyInOrder.objects.create(
        count_in_order=count,
        generalSupply=supply.general_supply,
        supply=supply,
        supply_in_preorder=line,
        supply_for_order=order,
        supply_in_booked_order=booked,
        lot=booked.lot if booked else supply.supplyLot,
        date_expired=booked.date_expired if booked else supply.expiredDate,
        date_created=booked.date_created if booked else supply.dateCreated,
        internalName=supply.general_supply.name,
        internalRef=supply.general_supply.ref,
    )


def _hold(supply, count):
    supply.countOnHold = (supply.countOnHold or 0) + count
    supply.save(update_fields=['countOnHold'])


def create_order(preorder, data, user, *, comment, date_to_send):
    """Створює замовлення або доповнює відкрите. Повертає (замовлення, чи нове).

    Викликати в транзакції: GenerateOrderError виникає до будь-яких змін.
    """
    from_stock = _picked_from_stock(preorder, data)
    from_booking = _picked_from_booking(preorder, data)
    if not from_stock and not from_booking:
        raise GenerateOrderError('Виберіть хоча б один товар для замовлення.')

    order, is_new = _target_order(preorder.place, data, user, comment=comment, date_to_send=date_to_send)
    order.save()
    order.add_preorder_to_related(preorder)
    for booked, count, line in from_booking:
        _take_booked(order, line, booked, count)
    for supply, count, line in from_stock:
        _add_line(order, line, supply, count)
        _hold(supply, count)
    return order, is_new


def _target_order(place, data, user, *, comment, date_to_send):
    """Нове замовлення або вибране відкрите замовлення цієї організації (ще не збережене)."""
    comment = clean_comment(comment)
    is_new = data.get('orderAction') != 'existing'
    if is_new:
        order = Order(userCreated=user, place=place, comment=comment or None, dateToSend=date_to_send)
    else:
        pk = data.get('uncompleted_orders') or ''
        if not pk:
            raise GenerateOrderError('Виберіть замовлення, до якого додати товар.')
        order = pk.isdecimal() and (
            visible_to(user, place.order_set.all()).select_for_update(of=('self',)).filter(pk=pk, isComplete=False).first())
        if not order:
            raise GenerateOrderError(f'Замовлення №{pk} вже відправлене або видалене. Виберіть інше чи створіть нове.')
        order.comment = '\n'.join(filter(None, [order.comment, comment])) or None
        if date_to_send:
            order.dateToSend = date_to_send
    if order.comment and len(order.comment) > ORDER_COMMENT_MAX:
        raise GenerateOrderError(f'Коментар задовгий: разом із наявним має бути до {ORDER_COMMENT_MAX} символів.')
    return order, is_new


def _take_booked(order, line, booked, count):
    """Кладе заброньоване в замовлення; резерв на складі вже враховано самим бронюванням."""
    _add_line(order, line, booked.supply, count, booked=booked)
    booked.countOnHold = (booked.countOnHold or 0) + count
    booked.save(update_fields=['countOnHold'])


def booked_cart_rows(cart, posted=None):
    """Рядки кошика броні. posted — request.POST після помилки, щоб не загубити введене."""
    rows = []
    for item in cart.bookedsupplyinorderincart_set.select_related(
            'supply__generalSupply__category', 'supply__supply', 'supply__supply_in_preorder',
    ).order_by('supply__generalSupply__name', 'id'):
        free = _free_in_booking(item.supply)
        value = min(item.count_in_order or 0, free)
        rows.append({'item': item, 'booked': item.supply, 'free': free,
                     'value': posted.get(f'count_{item.id}', value) if posted else value})
    return rows


def create_order_from_booked_cart(cart_id, data, user, *, comment, date_to_send):
    """Створює або доповнює замовлення товаром із кошика броні й прибирає кошик.

    Викликати в транзакції. Рядки з кількістю 0 не беруться: товар лишається в броні.
    """
    cart = BookedOrderInCart.objects.select_for_update().filter(pk=cart_id).first()
    if cart is None:
        raise GenerateOrderError('Цей кошик уже оформлено або видалено.')
    items = {item.supply_id: item for item in cart.bookedsupplyinorderincart_set.all()}
    bookings = (
        SupplyInBookedOrder.objects.select_for_update(of=('self',))
        .select_related('supply__general_supply', 'supply_in_preorder__supply_for_order')
        .filter(id__in=items, supply__isnull=False).order_by('id')
    )
    picked = []
    for booked in bookings:
        title = f'{booked.supply.general_supply.name}, LOT {booked.supply.supplyLot or "—"}'
        raw = (data.get(f'count_{items[booked.id].id}') or '0').strip()
        if not raw.isdecimal():
            raise GenerateOrderError(f'{title}: вкажіть кількість цілим числом.')
        free = _free_in_booking(booked)
        if int(raw) > free:
            raise GenerateOrderError(f'{title}: у броні доступно {free}, а вибрано {int(raw)}.')
        if int(raw):
            picked.append((booked, int(raw)))
    if not picked:
        raise GenerateOrderError('Вкажіть кількість хоча б для одного товару.')

    order, is_new = _target_order(cart.place, data, user, comment=comment, date_to_send=date_to_send)
    # Старі замовлення прив'язані до одного передзамовлення: беремо його рядок, якщо бронь без свого.
    order_lines = {} if is_new or not order.for_preorder else matching_lines(
        order.for_preorder.supplyinpreorder_set.order_by('id'), {booked.supply.general_supply_id for booked, _ in picked})
    order.save()
    preorders = {}
    for booked, count in picked:
        line = booked.supply_in_preorder or order_lines.get(booked.supply.general_supply_id)
        _take_booked(order, line, booked, count)
        if booked.supply_in_preorder and booked.supply_in_preorder.supply_for_order:
            preorders[booked.supply_in_preorder.supply_for_order_id] = booked.supply_in_preorder.supply_for_order
    for preorder in preorders.values():
        order.add_preorder_to_related(preorder)
    cart.delete()
    return order, is_new


def create_booking(preorder, data):
    """Бронює вибране зі складу для організації цього передзамовлення."""
    from_stock = _picked_from_stock(preorder, data)
    if not from_stock:
        raise GenerateOrderError('Для бронювання виберіть товар зі складу.')
    for supply, count, line in from_stock:
        _book(preorder.place, line, supply, count)


def _book(place, line, supply, count):
    """Додає до бронювання тієї самої партії для того самого рядка передзамовлення або створює нове."""
    booked = SupplyInBookedOrder.objects.select_for_update().filter(
        supply=supply, supply_in_preorder=line, supply_for_place=place).first()
    if booked:
        booked.count_in_order = (booked.count_in_order or 0) + count
        booked.save(update_fields=['count_in_order'])
    else:
        SupplyInBookedOrder.objects.create(
            count_in_order=count,
            generalSupply=supply.general_supply,
            supply=supply,
            supply_for_place=place,
            supply_in_preorder=line,
            lot=supply.supplyLot,
            date_expired=supply.expiredDate,
            date_created=supply.dateCreated,
            internalName=supply.general_supply.name,
            internalRef=supply.general_supply.ref,
        )
    _hold(supply, count)

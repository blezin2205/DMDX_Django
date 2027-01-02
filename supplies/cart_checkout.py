"""Кошики замовлення й передзамовлення: рядки таблиці, вибір «куди додати» та оформлення.

Кошик броні оформлюється у generate_order.py; перевірки залишку й запис рядків — спільні.
"""
from django.utils import timezone

from .access import visible_to
from .generate_order import (
    GenerateOrderError, ORDER_COMMENT_MAX, _add_line, _book, _free_on_stock, _hold, _target_order, clean_comment,
)
from .models import OrderInCart, Place, PreOrder, PreorderInCart, Supply, SupplyInPreorder
from .order_to_preorder import LINKABLE_STATES, matching_lines


def order_cart_rows(cart, posted=None):
    rows = []
    for item in cart.supplyinorderincart_set.select_related(
            'supply__general_supply__category').order_by('supply__general_supply__name', 'id'):
        free = _free_on_stock(item.supply) if item.supply else 0
        value = min(item.count_in_order or 0, free)
        rows.append({'item': item, 'supply': item.supply, 'free': free,
                     'value': posted.get(f'count_{item.id}', value) if posted else value})
    return rows


def preorder_cart_rows(cart, posted=None):
    return [
        {'item': item, 'general': item.general_supply,
         'value': posted.get(f'count_{item.id}', item.count_in_order) if posted else item.count_in_order or 0}
        for item in cart.supplyinpreorderincart_set.select_related('general_supply__category').order_by(
            'general_supply__category__name', 'general_supply__name', 'id')
    ]


def order_targets(place, cart):
    """Відкриті замовлення організації та її передзамовлення, до яких можна прив'язати нове замовлення."""
    in_cart = set(cart.supplyinorderincart_set.values_list('supply__general_supply', flat=True))
    preorders = list(place.preorder_set.filter(state_of_delivery__in=LINKABLE_STATES)
                     .prefetch_related('supplyinpreorder_set').order_by('-id'))
    for preorder in preorders:
        preorder.common_goods = sorted(matching_lines(preorder.supplyinpreorder_set.all(), in_cart - {None}))
    preorders.sort(key=lambda preorder: not preorder.common_goods)  # спершу ті, де є товар із кошика
    return {'uncompleted_orders': place.order_set.filter(isComplete=False).order_by('-id'), 'preorders': preorders}


def open_preorders(place, user):
    """Передзамовлення, до яких користувач ще може додати товар."""
    states = ['awaiting_from_customer', 'accepted_by_customer']
    if not user.isClient() and user.get_app_settings().enable_preorder_editing_awaiting_state:
        states += ['Awaiting', 'Partial']
    return visible_to(user, place.preorder_set.filter(state_of_delivery__in=states)).order_by('-id')


def find_place(user, pk):
    """Вибрана організація або None; клієнтові — лише його власна."""
    pk = str(pk or '')
    return visible_to(user, Place.objects.select_related('city_ref')).filter(pk=pk).first() if pk.isdecimal() else None


def _count(data, item, title):
    raw = (data.get(f'count_{item.id}') or '0').strip()
    if not raw.isdecimal():
        raise GenerateOrderError(f'{title}: вкажіть кількість цілим числом.')
    return int(raw)


def _locked_cart(queryset):
    cart = queryset.select_for_update().order_by('id').first()
    if cart is None:
        raise GenerateOrderError('Цей кошик уже оформлено або видалено.')
    return cart


def _picked_from_cart(cart, data):
    """[(партія, кількість)] з перевіркою вільного залишку; рядки з нулем пропускаються."""
    items = {item.supply_id: item for item in cart.supplyinorderincart_set.filter(supply__isnull=False)}
    picked = []
    for supply in Supply.objects.select_for_update(of=('self',)).select_related('general_supply').filter(
            id__in=items, general_supply__isnull=False).order_by('id'):
        title = f'{supply.general_supply.name}, LOT {supply.supplyLot or "—"}'
        count = _count(data, items[supply.id], title)
        free = _free_on_stock(supply)
        if count > free:
            raise GenerateOrderError(f'{title}: доступно {free}, а вибрано {count}. Залишок міг змінитися.')
        if count:
            picked.append((supply, count))
    if not picked:
        raise GenerateOrderError('Вкажіть кількість хоча б для одного товару.')
    return picked


def _preorder_to_link(place, data, picked):
    """Вибране передзамовлення і {товар: його рядок} для спільних товарів; (None, {}) — без прив'язки."""
    pk = data.get('selectedPreorder') or ''
    if not pk:
        return None, {}
    preorder = place.preorder_set.select_for_update().filter(
        pk=pk, state_of_delivery__in=LINKABLE_STATES).first() if pk.isdecimal() else None
    if preorder is None:
        raise GenerateOrderError(f'Передзамовлення №{pk} вже виконане або видалене. Виберіть інше.')
    lines = _lines_for(preorder, picked)
    if not lines:
        raise GenerateOrderError(f'У передзамовленні №{pk} немає вибраних у кошику товарів, які ще треба поставити. Виберіть інше або «Не прив\'язувати».')
    return preorder, lines


def _lines_for(preorder, picked):
    return matching_lines(preorder.supplyinpreorder_set.order_by('id'), {supply.general_supply_id for supply, _ in picked})


def checkout_order_cart(cart_id, place, data, user, *, comment, date_to_send):
    """Нове замовлення або доповнення відкритого. Повертає (замовлення, чи нове). Викликати в транзакції."""
    cart = _locked_cart(OrderInCart.objects.filter(pk=cart_id))
    picked = _picked_from_cart(cart, data)
    order, is_new = _target_order(place, data, user, comment=comment, date_to_send=date_to_send)
    if is_new:
        order.userCreated = cart.userCreated or user
        order.for_preorder, lines = _preorder_to_link(place, data, picked)
    else:
        lines = _lines_for(order.for_preorder, picked) if order.for_preorder else {}
    if data.get('isPinned') is not None:
        order.isPinned = True
    order.save()
    for supply, count in picked:
        _add_line(order, lines.get(supply.general_supply_id), supply, count)
        _hold(supply, count)
    cart.delete()
    return order, is_new


def book_order_cart(cart_id, place, data):
    """Бронює вміст кошика для організації; спільні товари — для вибраного передзамовлення."""
    cart = _locked_cart(OrderInCart.objects.filter(pk=cart_id))
    picked = _picked_from_cart(cart, data)
    _, lines = _preorder_to_link(place, data, picked)
    for supply, count in picked:
        _book(place, lines.get(supply.general_supply_id), supply, count)
    cart.delete()


def checkout_preorder_cart(cart_id, place, data, user, *, comment, is_complete):
    """Нове передзамовлення (договір) або доповнення наявного. Повертає (передзамовлення, чи нове)."""
    cart = _locked_cart(PreorderInCart.objects.filter(pk=cart_id, userCreated=user))
    totals = {}
    for item in cart.supplyinpreorderincart_set.select_related('general_supply').order_by('id'):
        count = _count(data, item, item.general_supply.name)
        if count:
            totals[item.general_supply] = totals.get(item.general_supply, 0) + count
    if not totals:
        raise GenerateOrderError('Вкажіть кількість хоча б для одного товару.')

    comment = clean_comment(comment)
    pk = data.get('selected_non_completed_preorder') or ''
    is_new = not pk
    if is_new:
        preorder = PreOrder(
            userCreated=cart.userCreated, place=place, comment=comment or None,
            isPreorder=user.isClient() or data.get('preorderType') != 'new_agreement',
            isPinned=not user.isClient() and data.get('isPinned') is not None,
            isComplete=is_complete, dateSent=timezone.localdate() if is_complete else None,
            state_of_delivery='accepted_by_customer' if is_complete else 'awaiting_from_customer',
        )
    else:
        preorder = pk.isdecimal() and open_preorders(place, user).select_for_update(of=('self',)).filter(pk=pk).first()
        if not preorder:
            raise GenerateOrderError(f'До передзамовлення №{pk} вже не можна додати товар. Виберіть інше чи створіть нове.')
        preorder.comment = '\n'.join(filter(None, [preorder.comment, comment])) or None
    if preorder.comment and len(preorder.comment) > ORDER_COMMENT_MAX:
        raise GenerateOrderError(f'Коментар задовгий: разом із наявним має бути до {ORDER_COMMENT_MAX} символів.')
    preorder.save()

    for general, count in totals.items():
        line = None if is_new else preorder.supplyinpreorder_set.filter(generalSupply=general).order_by('id').first()
        if line:
            line.count_in_order = (line.count_in_order or 0) + count
            line.save_count_in_order()
        else:
            SupplyInPreorder.objects.create(count_in_order=count, generalSupply=general, supply_for_order=preorder)
    if not is_new and preorder.should_track_delivery_status_on_quantity_edit():
        preorder.update_order_state_of_delivery_status()
    cart.delete()
    return preorder, is_new

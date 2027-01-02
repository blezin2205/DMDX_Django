"""Перенесення відкритого замовлення в бронювання його організації.

Резерв партії на складі не змінюється: штуки, що чекали в замовленні, чекають тепер у броні.
Товар, узятий із броні, повертається в ту саму бронь; узятий зі складу додається до броні
тієї самої партії й того самого рядка передзамовлення або створює нову.
"""
from django.db import transaction

from .models import Order, Supply, SupplyInBookedOrder
from .np_waybills import delete_order_waybills


def _obstacle(order, lines):
    """Чому замовлення не можна перенести; '' — можна."""
    if order is None or order.isComplete:
        return 'його вже відправлено, об\'єднано, перенесено або видалено. Оновіть сторінку.'
    if order.place_id is None:
        return 'не вказано організацію.'
    if not lines:
        return 'у ньому немає товарів.'
    gone = [f'{line.internalName or line.generalSupply or "Товар"}, LOT {line.lot or "—"}' for line in lines if line.supply_id is None]
    if gone:
        return 'цих партій уже немає на складі: ' + '; '.join(gone) + '.'
    return ''


def convert_to_booking(order_id):
    """Переносить усе замовлення або нічого. Повертає текст помилки або ''."""
    failed = 'Замовлення не перенесено в бронювання: '
    order = Order.objects.filter(pk=order_id).first()
    # спершу перевірки, щоб не видалити накладну замовлення, яке однаково лишиться
    obstacle = _obstacle(order, list(order.supplyinorder_set.select_related('generalSupply')) if order else [])
    if obstacle:
        return failed + obstacle
    errors = delete_order_waybills(order)
    if errors:
        return failed + 'лишилися накладні Нової Пошти. ' + ' '.join(errors)

    with transaction.atomic():
        # поки чекали на НП або блокування, замовлення могли змінити
        order = Order.objects.select_for_update().filter(pk=order_id).first()
        lines = list(order.supplyinorder_set.select_for_update(of=('self',))
                     .select_related('generalSupply').order_by('id')) if order else []
        obstacle = _obstacle(order, lines)
        if not obstacle and order.npdeliverycreateddetailinfo_set.exists():
            obstacle = 'для нього щойно створили нову накладну.'
        if obstacle:
            return failed + obstacle
        # партії блокуємо першими: два перенесення не створять дві броні однієї партії
        supplies = {supply.pk: supply for supply in Supply.objects.select_for_update(of=('self',))
                    .select_related('general_supply').filter(pk__in={line.supply_id for line in lines}).order_by('pk')}
        for line in lines:
            if line.supply_in_booked_order_id:
                _return_to_booking(line)
            elif line.count_in_order:
                _book_line(line, supplies[line.supply_id], order.place_id)
        order.delete()
    return ''


def _return_to_booking(line):
    booked = SupplyInBookedOrder.objects.select_for_update().get(pk=line.supply_in_booked_order_id)
    booked.countOnHold = max((booked.countOnHold or 0) - (line.count_in_order or 0), 0)
    booked.save(update_fields=['countOnHold'])


def _book_line(line, supply, place_id):
    booked = SupplyInBookedOrder.objects.select_for_update().filter(
        supply=supply, supply_in_preorder=line.supply_in_preorder_id, supply_for_place=place_id).order_by('id').first()
    if booked:
        booked.count_in_order = (booked.count_in_order or 0) + line.count_in_order
        booked.save(update_fields=['count_in_order'])
        return
    general = supply.general_supply
    SupplyInBookedOrder.objects.create(
        count_in_order=line.count_in_order,
        generalSupply=general,
        supply=supply,
        supply_for_place_id=place_id,
        supply_in_preorder_id=line.supply_in_preorder_id,
        lot=supply.supplyLot,
        date_expired=supply.expiredDate,
        date_created=supply.dateCreated,
        internalName=general.name if general else line.internalName,
        internalRef=general.ref if general else line.internalRef,
    )

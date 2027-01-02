"""Зняття броні: спільне для сторінки броні та закриття передзамовлень."""
from django.db.models import F
from django.db.models.functions import Greatest

from ..models import BookedOrderInCart, BookedSupplyInOrderInCart, Supply


def release_booking(booked):
    """Знімає бронь, повертає товар у вільний залишок і каже, скільки штук звільнено.

    Те, що вже лежить у замовленні (countOnHold), лишається заброньованим: інакше ці штуки
    стали б вільними на складі, хоча замовлення на них ще чекає.
    """
    in_orders = booked.countOnHold or 0
    released = max((booked.count_in_order or 0) - in_orders, 0)
    BookedSupplyInOrderInCart.objects.filter(supply=booked).delete()
    if released:
        Supply.objects.filter(pk=booked.supply_id).update(countOnHold=Greatest(F('countOnHold') - released, 0))
    if in_orders:
        if released:
            booked.count_in_order = in_orders
            booked.save(update_fields=['count_in_order'])
    else:
        booked.delete()
    return released


def drop_empty_booked_carts(place_id):
    BookedOrderInCart.objects.filter(place=place_id, bookedsupplyinorderincart__isnull=True).delete()

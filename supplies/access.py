"""Клієнт бачить записи лише своїх організацій (Place.user): замовлення,
передзамовлення, бронювання, прилади, сервісні нотатки,
контактні особи й самі картки організацій.

Для чужого запису відповідь така сама, як для неіснуючого: 404.
Працівників ці обмеження не стосуються.
"""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.http import Http404

from .models import (
    BookedOrderInCart, Device, Order, Place, PreOrder, ServiceNote,
    SupplyInBookedOrder, SupplyInOrder, SupplyInPreorder, Workers,
)

# модель -> шлях від неї до користувачів організації
_OWNER_PATHS = {
    Place: 'user',
    Order: 'place__user',
    PreOrder: 'place__user',
    SupplyInOrder: 'supply_for_order__place__user',
    SupplyInPreorder: 'supply_for_order__place__user',
    SupplyInBookedOrder: 'supply_for_place__user',
    BookedOrderInCart: 'place__user',
    Device: 'in_place__user',
    ServiceNote: 'for_place__user',
    Workers: 'for_place__user',
}


def visible_to(user, queryset):
    """Те саме, що queryset, але для клієнта — лише записи його організацій."""
    if not user.isClient():
        return queryset
    own_places = Place.objects.filter(user=user)
    path = _OWNER_PATHS[queryset.model]
    if path == 'user':
        return queryset.filter(pk__in=own_places)
    return queryset.filter(**{path.replace('__user', '__in'): own_places})


def team_only(view_func):
    """Декоратор view: лише працівники. Клієнту — 404, без входу — сторінка входу."""
    @login_required(login_url='login')
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if request.user.isClient():
            raise Http404
        return view_func(request, *args, **kwargs)
    return wrapper


def client_sees_only_own(model, param):
    """Декоратор view: вимагає входу й не пускає клієнта до чужого запису.

    param — назва параметра з id: в адресі, POST або GET.
    """
    def decorator(view_func):
        @login_required(login_url='login')
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if request.user.isClient():
                # Перевіряємо кожне передане значення: view може читати id з будь-якого місця.
                ids = {
                    str(source[param]) for source in (kwargs, request.POST, request.GET)
                    if param in source
                }
                own = visible_to(request.user, model.objects.all())
                if not ids or not all(i.isdecimal() and own.filter(pk=i).exists() for i in ids):
                    raise Http404
            return view_func(request, *args, **kwargs)
        return wrapper
    return decorator

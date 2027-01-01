"""Безпечні ORM-патерни: COUNT через підзапит замість JOIN + GROUP BY."""
from django.db.models import Count, Exists, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce

from .models import Place


def related_count_subquery(model, fk_field):
    """
    Корельований COUNT для one-to-many / FK.
    Кілька таких анотацій у одному queryset не дають cartesian product.
    """
    return Coalesce(
        Subquery(
            model.objects.filter(**{fk_field: OuterRef('pk')})
            .values(fk_field)
            .annotate(_cnt=Count('pk'))
            .values('_cnt')[:1],
            output_field=IntegerField(),
        ),
        0,
        output_field=IntegerField(),
    )


def devices_list_queryset(qs):
    """Список приладів: general_device, клієнт і місто в одному запиті."""
    return qs.select_related(
        'general_device',
        'in_place',
        'in_place__city_ref',
        'in_city',
    )


_UK_ALPHABET = {letter: index for index, letter in enumerate('абвгґдеєжзиіїйклмнопрстуфхцчшщьюя')}


def uk_sort_key(text):
    """Український алфавіт: сортування в базі ставить «І», «Є», «Ґ» не на свої місця."""
    return [(1, _UK_ALPHABET[c]) if c in _UK_ALPHABET else (0, ord(c)) for c in (text or '').lower()]


def places_for_filter_queryset():
    """Queryset для ModelChoiceFilter «Клієнт» — Place.__str__ читає city_ref."""
    return Place.objects.select_related('city_ref').order_by('name')


def place_choice_label(place):
    city = (place.city_ref.name if place.city_ref_id and place.city_ref else None) or place.city or '—'
    return f'{place.name}, {city}'


def servicenotes_list_queryset(qs):
    """Сервісні записи: інженер і клієнт з містом без N+1 у таблиці."""
    return qs.select_related(
        'from_user',
        'for_place',
        'for_place__city_ref',
    )


def orders_with_unsent_np_document(orders_qs):
    """
    Замовлення, у яких є хоч одна накладна НП, ще не передана до відправки:
    лише для таких є сенс друкувати маркування і додавати накладну до реєстру.
    """
    from .np_waybills import unsent_waybills

    return orders_qs.filter(
        Exists(unsent_waybills().filter(for_order_id=OuterRef('pk'))),
    ).order_by('-id').distinct()

"""Вибір адреси Нової Пошти: місто → відділення або вулиця.

Спільне для адрес відправника (налаштування) і адрес доставки клієнта.
Запити до НП не падають і не зависають: замість винятку повертається текст помилки.
"""
import logging

import requests
from django.conf import settings
from django.db import transaction

from .NPModels import NPCity

logger = logging.getLogger(__name__)

NP_UNAVAILABLE = 'Нова Пошта не відповідає. Спробуйте ще раз за хвилину.'
DELIVERY_TYPES = ('Warehouse', 'Doors')
SEARCH_LIMIT = 25


def np_call(model, method, properties=None, timeout=20):
    """Запит до НП. Повертає (список даних, текст помилки або '')."""
    payload = {
        'apiKey': settings.NOVA_POSHTA_API_KEY,
        'modelName': model,
        'calledMethod': method,
        'methodProperties': properties or {},
    }
    try:
        answer = requests.post(settings.NOVA_POSHTA_API_URL, json=payload, timeout=timeout).json()
    except (requests.RequestException, ValueError) as error:
        logger.warning('NP %s.%s: %s', model, method, type(error).__name__)
        return [], NP_UNAVAILABLE
    if not isinstance(answer, dict):
        return [], NP_UNAVAILABLE
    errors = answer.get('errors') or []
    if errors:
        errors = errors.values() if isinstance(errors, dict) else errors if isinstance(errors, list) else [errors]
        return [], 'Нова Пошта: ' + '; '.join(str(error) for error in errors)
    data = answer.get('data')
    return (data if isinstance(data, list) else []), ''


def find_city(ref):
    return NPCity.objects.filter(ref=ref).first() if ref else None


def search_addresses(city_ref, delivery_type, text):
    """Відділення (Warehouse) або вулиці (Doors) міста."""
    properties = {'CityRef': city_ref, 'FindByString': text.capitalize(), 'Page': '1', 'Limit': str(SEARCH_LIMIT)}
    if delivery_type == 'Doors':
        return np_call('Address', 'getStreet', properties)
    return np_call('Address', 'getWarehouses', {**properties, 'Language': 'UA'})


def address_from_post(data, counterparty_ref):
    """Поля для SenderNPPlaceInfo / DeliveryPlace з форми. Повертає (поля, текст помилки або '')."""
    delivery_type = data.get('recipientType')
    city = find_city(data.get('np-cityref'))
    ref = (data.get('np-streetRef') or '').strip()
    name = (data.get('streetName') or '').strip()
    if delivery_type not in DELIVERY_TYPES:
        return None, 'Виберіть, куди або звідки відправляти: відділення чи адреса.'
    if city is None:
        return None, 'Виберіть місто зі списку.'
    if not ref or not name:
        return None, 'Виберіть вулицю зі списку.' if delivery_type == 'Doors' else 'Виберіть відділення зі списку.'

    if delivery_type == 'Doors':
        # для адреси НП потребує не REF вулиці, а REF збереженої в неї адреси з номером будинку
        building = (data.get('streetNumber') or '').strip()
        if not building:
            return None, 'Вкажіть номер будинку.'
        rows, error = np_call('Address', 'save', {
            'CounterpartyRef': counterparty_ref,
            'StreetRef': ref,
            'BuildingNumber': building,
            'Flat': (data.get('flatNumber') or '').strip(),
            'Note': (data.get('comment') or '').strip(),
        })
        if error:
            return None, error
        ref = rows[0].get('Ref') if rows else None
        if not ref:
            return None, 'Нова Пошта не зберегла адресу. Перевірте вулицю й номер будинку.'
        name = rows[0].get('Description') or f'{name}, {building}'
    return {
        'cityName': city.name, 'city_ref_NP': city.ref,
        'addressName': name[:200], 'address_ref_NP': ref, 'deliveryType': delivery_type,
    }, ''


def refresh_cities():
    """Оновлює довідник міст. Старий список замінюється лише після повної відповіді НП."""
    rows, error = np_call('Address', 'getCities', {'Page': '0'}, timeout=60)
    if error:
        return 0, error
    cities = [NPCity(
        name=row.get('Description'), ref=row['Ref'], area=row.get('Area'),
        settlementType=row.get('SettlementType'), cityID=row.get('CityID'),
        settlementTypeDescription=row.get('SettlementTypeDescription'), areaDescription=row.get('AreaDescription'),
    ) for row in rows if row.get('Ref') and row.get('Description')]
    if not cities or len(cities) < NPCity.objects.count() / 2:
        return 0, 'Нова Пошта повернула неповний список міст.'
    with transaction.atomic():
        NPCity.objects.all().delete()
        NPCity.objects.bulk_create(cities, batch_size=1000)
    return len(cities), ''

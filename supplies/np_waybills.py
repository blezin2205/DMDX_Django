"""Накладні НП замовлення: їх може бути кілька, і кожна живе окремо.

Накладна — NPDeliveryCreatedDetailInfo. Її статус (StatusNPParselFromDoucmentID) зʼявляється
після відповіді НП, тож у щойно створеної накладної статусу ще може не бути.
Усі накладні замовлення зі статусами дає Order.waybills().
"""
import logging

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse

from .models import NPDeliveryCreatedDetailInfo, StatusNPParselFromDoucmentID
from .np_address import NP_UNAVAILABLE, np_call

logger = logging.getLogger(__name__)

# 2 — видалена, 9 — отримана: далі статус не зміниться
FINAL_STATUS_CODES = ('2', '9')
# накладної в НП уже немає (2, 3) або її не видаляють, бо від посилки відмовились (102, 103)
_NOTHING_TO_DELETE_CODES = ('2', '3', '102', '103')
# клітинки аркуша А4 для маркування 85×85: зліва направо, потім униз
MARKING_POSITIONS = (1, 2, 3, 4, 5, 6)


def has_waybill(order):
    """Чи є накладна, що ще існує в НП."""
    return any(not waybill.is_gone for waybill in order.waybills())


def tracking_query(document):
    """Елемент запиту getStatusDocuments для накладної."""
    user = document.userCreated
    return {'DocumentNumber': document.document_id, 'Phone': (user.mobNumber if user else '') or ''}


def delete_waybill(document):
    """Видалити одну накладну в НП і в нас. Повертає текст помилки або ''.

    Якщо НП відмовила, а накладна ще діє, запис лишається: інакше вона зникла б з очей, але не з НП.
    """
    _, error = np_call('InternetDocument', 'delete', {'DocumentRefs': document.ref})
    if error and error != NP_UNAVAILABLE:
        rows, _ = np_call('TrackingDocument', 'getStatusDocuments', {'Documents': [tracking_query(document)]})
        code = str(rows[0].get('StatusCode', '')) if rows and isinstance(rows[0], dict) else ''
        logger.warning('NP waybill %s: delete refused (status %s): %s', document.document_id, code or '?', error)
        if code in _NOTHING_TO_DELETE_CODES:
            error = ''
    if error:
        return error
    with transaction.atomic():
        StatusNPParselFromDoucmentID.objects.filter(
            docNumber=document.document_id, for_order_id=document.for_order_id).delete()
        document.delete()
    return ''


def delete_order_waybills(order):
    """Видалити всі накладні перед видаленням замовлення. Повертає список помилок; порожній — видалено всі."""
    waybills = order.waybills()
    # посилку вже прийняла НП: нічого не чіпаємо, щоб не видалити лише частину накладних
    accepted = [d for d in waybills if not d.is_deletable and d.status_code not in _NOTHING_TO_DELETE_CODES]
    if accepted:
        return [f'№{d.document_id}: {d.tracking.status_desc}.' for d in accepted]
    return [f'№{d.document_id}: {error}' for d in waybills if (error := delete_waybill(d))]


def marking_print_url(document_ids):
    """Сторінка друку маркування: вибір першої клітинки, далі PDF."""
    return f"{reverse('np_marking_print')}?docs={','.join(map(str, document_ids))}"


def marking_labels(documents):
    """Наклейки у порядку друку: по одній на місце. Повертає (список, чи відома кількість місць усіх накладних)."""
    seats = dict(StatusNPParselFromDoucmentID.objects.filter(
        docNumber__in=[d.document_id for d in documents]).values_list('docNumber', 'seatsAmount'))
    # у щойно створеної накладної статусу в нас ще немає — питаємо НП
    new = [d for d in documents if not str(seats.get(d.document_id) or '').isdecimal()]
    if new:
        rows, _ = np_call('TrackingDocument', 'getStatusDocuments', {
            'Documents': [tracking_query(d) for d in new[:100]]}, timeout=5)
        seats.update({str(row.get('Number')): row.get('SeatsAmount') for row in rows if isinstance(row, dict)})
    labels, exact = [], True
    for document in documents:
        count = str(seats.get(document.document_id) or '')
        count = int(count) if count.isdecimal() else 0
        exact = exact and count > 0
        count = count or 1
        labels += [{'number': document.document_id, 'seat': f'{seat}/{count}'} for seat in range(1, count + 1)]
    return labels, exact


def marking_pdf(refs, position):
    """PDF А4 з маркуванням, починаючи з клітинки position. Повертає (байти або None, текст помилки або '')."""
    payload = {
        'apiKey': settings.NOVA_POSHTA_API_KEY,
        'modelName': 'InternetDocument',
        'calledMethod': 'printFull',
        'methodProperties': {
            'printForm': 'Marking_85x85', 'PageFormat': 'A4', 'Type': 'pdf8',
            'Copies': 1, 'Position': position, 'DocumentRefs': list(refs),
        },
    }
    try:
        # gunicorn обриває запит на 20-й секунді
        response = requests.post(settings.NOVA_POSHTA_API_URL, json=payload, timeout=18)
    except requests.RequestException as error:
        logger.warning('NP InternetDocument.printFull: %s', type(error).__name__)
        return None, NP_UNAVAILABLE
    if response.content.startswith(b'%PDF'):
        return response.content, ''
    try:
        errors = response.json().get('errors') or []
    except (ValueError, AttributeError):
        errors = []
    errors = list(errors.values()) if isinstance(errors, dict) else errors if isinstance(errors, list) else [errors]
    logger.warning('NP InternetDocument.printFull: HTTP %s, no PDF: %s', response.status_code, errors)
    return None, 'Нова Пошта: ' + '; '.join(map(str, errors)) if errors else 'Нова Пошта не повернула PDF. Спробуйте ще раз.'


def unsent_waybills():
    """Накладні, ще не передані до відправки: код 1 або щойно створені, без статусу (у незакритих замовленнях)."""
    status = StatusNPParselFromDoucmentID.objects.filter(
        docNumber=OuterRef('document_id'), for_order_id=OuterRef('for_order_id'))
    return NPDeliveryCreatedDetailInfo.objects.filter(
        Exists(status.filter(status_code='1')) | Q(~Exists(status), for_order__isComplete=False))


def filter_orders_by_np_state(orders, value):
    """'0' — хоч одна накладна в дорозі; '1' — є доставлені й жодної в дорозі."""
    statuses = StatusNPParselFromDoucmentID.objects.filter(for_order_id=OuterRef('pk'))
    on_the_way = Exists(statuses.exclude(status_code='9'))
    if value == '1':
        return orders.filter(Exists(statuses.filter(status_code='9')), ~on_the_way)
    if value == '0':
        return orders.filter(on_the_way)
    return orders

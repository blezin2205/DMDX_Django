"""Накладні НП замовлення: їх може бути кілька, і кожна живе окремо.

Накладна — NPDeliveryCreatedDetailInfo. Її статус (StatusNPParselFromDoucmentID) зʼявляється
після відповіді НП, тож у щойно створеної накладної статусу ще може не бути.
Усі накладні замовлення зі статусами дає Order.waybills().
"""
import logging

from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from .models import NPDeliveryCreatedDetailInfo, StatusNPParselFromDoucmentID
from .np_address import NP_UNAVAILABLE, np_call

logger = logging.getLogger(__name__)

# 2 — видалена, 9 — отримана: далі статус не зміниться
FINAL_STATUS_CODES = ('2', '9')
# накладної в НП уже немає (2, 3) або її не видаляють, бо від посилки відмовились (102, 103)
_NOTHING_TO_DELETE_CODES = ('2', '3', '102', '103')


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

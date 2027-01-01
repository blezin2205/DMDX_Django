from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseRedirect, HttpResponse, FileResponse, JsonResponse
from .NPModels import *
from django.views.decorators.http import require_POST
from .access import client_sees_only_own, team_only
from .decorators import allowed_users
from .np_address import SEARCH_LIMIT, find_city, refresh_cities, search_addresses
from .np_waybills import (
    FINAL_STATUS_CODES, MARKING_POSITIONS, delete_waybill, marking_labels, marking_pdf, marking_print_url, tracking_query,
)
from .views import update_order_status_core, _order_singleton_for_card
from .forms import *
import json
from django.contrib import messages
import requests
from django_htmx.http import trigger_client_event
import threading
from channels.layers import get_channel_layer
from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
import datetime
import logging
import re
import asyncio
import aiohttp
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Iterable, List, Tuple
import time
from django.db import transaction
from django.db.models import F, Func, Q, QuerySet, TextField, Value
from django.utils import timezone, translation
import ssl
from django.core.paginator import Paginator
from django.core.cache import cache

logger = logging.getLogger(__name__)

from .topbar_cart_counts import queryset_orders_with_uncompleted_np_tracking


def sendTurboSMSRequest(text, recipients):
    auth_token = 'b38b9b168929ecd6568ceede5432f2cd7b12d1c8'
    hed = {'Authorization': 'Bearer ' + auth_token}
    data = {
        "recipients": recipients,
        "sms": {
            "sender": "DIAMEDIX",
            "text": text,
        }
    }

    url = 'https://api.turbosms.ua/message/send.json'
    response = requests.post(url, json=data, headers=hed)
    print(response)
    print(response.json())


def httpRequest(request):


    param = {'apiKey': settings.NOVA_POSHTA_API_KEY,
             'modelName': 'Counterparty',
             'calledMethod': 'getCounterpartyContactPersons',
             'methodProperties': {'Ref': settings.NOVA_POSHTA_SENDER_DMDX_REF}}

    getListOfCitiesParams = {
        "apiKey": settings.NOVA_POSHTA_API_KEY,
        "modelName": "Address",
        "calledMethod": "getCities",
        "methodProperties": {
            "Page" : "0"
        }
    }
    user = request.user
    data = requests.get(settings.NOVA_POSHTA_API_URL, data=json.dumps(param)).json()
    #
    # for obj in data["data"]:
    #     if obj["Description"] == 'Степанов Олександр Вячеславович':
    #         print(obj["Ref"], obj["Phones"])
    #         user.np_contact_sender_ref = obj["Ref"]
    #         user.mobNumber = obj["Phones"]
    #         user.save()

    return render(request, "supplies/http_response.html", {'data': data["data"]})


@team_only
def nova_poshta_registers(request):
    """Реєстри НП. Пошук — за номером реєстру, накладної або за замовленням."""
    query = request.GET.get('q', '').strip()
    registers = RegisterNPInfo.objects.order_by('-id')
    if query:
        registers = registers.annotate(
            orders_text=Func(F('for_orders'), Value(' '), function='array_to_string', output_field=TextField()),
            documents_text=Func(F('documentsId'), Value(' '), function='array_to_string', output_field=TextField()),
        )
        for word in query.split():
            registers = registers.filter(
                Q(barcode_string__icontains=word) | Q(date__icontains=word)
                | Q(orders_text__icontains=word) | Q(documents_text__icontains=word))
    page = Paginator(registers, 12).get_page(request.GET.get('page'))
    for register in page:
        # «№19933 - Клініка, Місто» -> номер замовлення й назва
        register.lines = []
        for text in register.for_orders or []:
            match = re.match(r'№(\d+)\s*-\s*(.*)', text, re.S)
            register.lines.append((int(match[1]), match[2]) if match else (None, text))
    numbers = [number for register in page for number, _ in register.lines if number]
    return render(request, 'supplies/nova_poshta/nova_poshta_registers.html', {
        'title': 'Реєстри Нової Пошти',
        'registers': page,
        'query': query,
        'existing_orders': set(Order.objects.filter(pk__in=numbers).values_list('pk', flat=True)),
    })


class WaybillError(Exception):
    """Причина, з якої накладну не створено; текст показується у вікні."""


def _limit_recipient(form, place):
    """Отримувач: лише адреси й контакти цієї організації, контакт — збережений у Новій Пошті."""
    form.fields['worker_NP'].queryset = place.workers.filter(ref_NP__isnull=False, ref_counterparty_NP__gt='')
    form.fields['address_NP'].queryset = place.delivery_places.all()
    for name in ('worker_NP', 'address_NP'):
        form.fields[name].required = True
        form.fields[name].empty_label = 'Виберіть зі списку'


def threading_create_np_document_async(request, data, order_id, redirect_url=False):
    order = Order.objects.get(id=order_id)
    user = request.user
    for_place = order.place
    deliveryInfo = for_place.address_NP
    deliveryType = deliveryInfo.deliveryType
    sender_places = SenderNPPlaceInfo.objects.filter(for_user=request.user)

    inputForm = CreateNPParselForm(data, instance=order)
    placeForm = ClientFormForParcel(data, instance=for_place)
    inputForm.fields['sender_np_place'].queryset = sender_places
    _limit_recipient(placeForm, for_place)

    if inputForm.is_valid() and placeForm.is_valid():
        dateSend = inputForm.cleaned_data['dateDelivery'].strftime('%d.%m.%Y')
        sender_np_place = inputForm.cleaned_data['sender_np_place']
        payment_money_type = inputForm.cleaned_data['payment_money_type']
        payment_user_type = inputForm.cleaned_data['payment_user_type']
        width = inputForm.cleaned_data['width']
        length = inputForm.cleaned_data['length']
        height = inputForm.cleaned_data['height']
        weight = inputForm.cleaned_data['weight']
        description = inputForm.cleaned_data['description']
        cost = inputForm.cleaned_data['cost']
        cargo_type = inputForm.cleaned_data['cargo_type']
        sender_ref = settings.NOVA_POSHTA_SENDER_DMDX_REF

        volumeGeneral = float(width / 100) * float(length / 100) * float(height / 100)

        sender_place = inputForm.cleaned_data['sender_np_place']
        recipient_address = placeForm.cleaned_data['address_NP']
        recipient_worker = placeForm.cleaned_data['worker_NP']

        weight_input_field_list = data.getlist('weight_input_field') or []
        width_input_field_list = data.getlist('width_input_field') or []
        length_input_field_list = data.getlist('length_input_field') or []
        height_input_field_list = data.getlist('height_input_field') or []
        
        if cargo_type == CargoType.DOCUMENTS.value:
            print("cargo_type DOCUMENTS: ", cargo_type)
            options_seat_list = [{
                "weight": str(weight)
            }]
        else:
            volumetric_volume = float(width) / 100 * float(length) / 100 * float(height) / 100
            options_seat_list = [{
            "volumetricVolume": str(volumetric_volume),
            "volumetricWidth": str(width),
            "volumetricLength": str(length),
            "volumetricHeight": str(height),
            "weight": str(weight)
            }]
            
        for i in range(len(weight_input_field_list)):
            cell_weight = weight_input_field_list[i]
            cell_width = width_input_field_list[i]
            cell_length = length_input_field_list[i]
            cell_height = height_input_field_list[i]
            if cargo_type == CargoType.DOCUMENTS.value:
                options_seat = {
                "weight": str(cell_weight)
            }
            else:
                volumetric_volume_cell = float(cell_width) / 100 * float(cell_length) / 100 * float(cell_height) / 100
                options_seat = {
                "volumetricVolume": str(volumetric_volume_cell),
                "volumetricWidth": str(cell_width),
                "volumetricLength": str(cell_length),
                "volumetricHeight": str(cell_height),
                "weight": str(cell_weight)
            }
            options_seat_list.append(options_seat)

        params = {
            "apiKey": settings.NOVA_POSHTA_API_KEY,
            "modelName": "InternetDocument",
            "calledMethod": "save",
            "methodProperties": {
                "PayerType": payment_user_type,
                "PaymentMethod": payment_money_type,
                "DateTime": dateSend,
                "CargoType": cargo_type,
                "ServiceType": f'{sender_place.deliveryType}{deliveryType}',
                "Description": description,
                "Cost": str(cost),
                "CitySender": sender_np_place.city_ref_NP,
                "Sender": sender_ref,
                "SenderAddress": sender_np_place.address_ref_NP,
                "ContactSender": request.user.np_contact_sender_ref,
                "SendersPhone": request.user.mobNumber,
                "CityRecipient": recipient_address.city_ref_NP,
                "Recipient": recipient_worker.ref_counterparty_NP,
                "RecipientAddress": recipient_address.address_ref_NP,
                "ContactRecipient": recipient_worker.ref_NP,
                "RecipientsPhone": recipient_worker.telNumber,
                "OptionsSeat": options_seat_list,
            }
        }

        try:
            data = requests.get(settings.NOVA_POSHTA_API_URL, data=json.dumps(params), timeout=40).json()
        except (requests.RequestException, ValueError) as error:
            logger.warning('NP InternetDocument.save: %s', type(error).__name__)
            raise WaybillError('Нова Пошта не відповіла. Накладна могла створитися: перед повтором перевірте кабінет НП.')

        workr_postition = ''
        if recipient_worker.position:
            workr_postition = recipient_worker.position

        worker_name = f'{recipient_worker}, {workr_postition}, телефон: {recipient_worker.telNumber}'
        address_name = f'{recipient_address.cityName}, {recipient_address.addressName}'

        if data.get("success") is True and data.get("data"):
            list = data["data"][0]
            ref = list["Ref"]
            cost = list["CostOnSite"]
            estimated_date = list["EstimatedDeliveryDate"]
            id_number = int(list["IntDocNumber"])
            detailInfo = NPDeliveryCreatedDetailInfo(document_id=id_number,
                                                    ref=ref, cost_on_site=cost,
                                                    estimated_time_delivery=estimated_date,
                                                    recipient_worker=worker_name,
                                                    recipient_address=address_name,
                                                    for_order=order,
                                                    userCreated=user)
            detailInfo.save()
            user.np_last_choosed_delivery_place_id = sender_place.id
            user.save(update_fields=['np_last_choosed_delivery_place_id'])
            url_to_redirect = None

            if redirect_url:
                url_to_redirect = marking_print_url([detailInfo.pk])
            
            return url_to_redirect    
        else:
            problems = [str(error) for key in ('errors', 'warnings', 'info') for error in data.get(key) or []]
            raise WaybillError('\n'.join(problems) or 'Нова Пошта не створила накладну.')

    problems = [
        f'{form.fields[field].label}: {" ".join(errors)}' if field in form.fields else ' '.join(errors)
        for form in (inputForm, placeForm) for field, errors in form.errors.items()]
    raise WaybillError('\n'.join(problems))


@team_only
@translation.override('uk')
def create_np_document_for_order(request, order_id):
    order = get_object_or_404(Order.objects.select_related('place__address_NP', 'place__worker_NP'), id=order_id)
    place = order.place
    if request.method == 'POST':
        if place.address_NP is None:
            return JsonResponse({'status': 'error', 'message': 'У клієнта не вибрано адресу доставки.'})
        try:
            url_to_redirect = threading_create_np_document_async(
                request, request.POST, order_id, 'save_and_print' in request.POST)
        except WaybillError as error:
            return JsonResponse({'status': 'error', 'message': str(error)})
        except Exception:
            logger.exception('waybill for order %s', order_id)
            return JsonResponse({'status': 'error', 'message': (
                'Сталася помилка. Накладна могла створитися: перед повтором перевірте кабінет НП.')})
        return JsonResponse({'status': 'success', 'order_id': order_id, 'url_to_redirect': url_to_redirect})

    sender_places = SenderNPPlaceInfo.objects.filter(for_user=request.user)
    input_form = CreateNPParselForm(instance=order)
    input_form.fields['sender_np_place'].queryset = sender_places
    input_form.fields['sender_np_place'].initial = sender_places.filter(
        id=request.user.np_last_choosed_delivery_place_id).first()
    place_form = ClientFormForParcel(instance=place)
    _limit_recipient(place_form, place)
    return render(request, 'supplies/nova_poshta/create_new_np_order_doc.html', {
        'inputForm': input_form, 'placeForm': place_form, 'order': order,
        'has_sender': sender_places.exists() and request.user.np_contact_sender_ref,
        'waybills': order.waybills(),
    })


@team_only
def np_marking_print(request):
    """Друк маркування на А4. Без position — вибір першої вільної клітинки (з modal=1 — вміст вікна), з position — PDF."""
    ids = request.GET.get('docs', '').split(',')
    if not all(i.isascii() and i.isdecimal() and len(i) < 10 for i in ids):
        raise Http404
    documents = list(NPDeliveryCreatedDetailInfo.objects.filter(pk__in=ids).order_by('for_order_id', 'id'))
    if not documents:
        raise Http404
    error = ''
    position = request.GET.get('position')
    if position is not None:
        if position not in map(str, MARKING_POSITIONS):
            raise Http404
        pdf, error = marking_pdf([d.ref for d in documents], int(position))
        if pdf:
            response = HttpResponse(pdf, content_type='application/pdf')
            response['Content-Disposition'] = 'inline; filename="np-marking.pdf"'
            response['Cache-Control'] = 'private, no-store'
            return response
    labels, exact = marking_labels(documents)
    in_modal = 'modal' in request.GET and position is None
    template = 'partials/np/marking_print_modal.html' if in_modal else 'supplies/nova_poshta/marking_print.html'
    return render(request, template, {
        'title': 'Друк маркування', 'documents': documents, 'docs': ','.join(str(d.pk) for d in documents),
        'positions': MARKING_POSITIONS, 'error': error, 'in_modal': in_modal,
        # попередній вигляд показує лише перший аркуш
        'labels': json.dumps(labels[:len(MARKING_POSITIONS)]), 'label_count': len(labels), 'exact': exact,
    }, status=502 if error else 200)


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
@require_POST
def address_getCities(request):
    count, error = refresh_cities()
    if error:
        messages.error(request, f'{error} Довідник міст залишився без змін.')
    else:
        messages.success(request, f'Довідник міст оновлено: {count}.')
    return redirect('add_np_sender_place')


@login_required(login_url='login')
@require_POST
def search_city(request):
    text = request.POST.get('search', '').strip()
    found = NPCity.objects.filter(name__istartswith=text).order_by('name', 'areaDescription') if len(text) > 1 else NPCity.objects.none()
    cities = list(found[:51])
    # точна назва — першою: «Київ» раніше за «Київець»
    cities.sort(key=lambda city: city.name.lower() != text.lower())
    return render(request, 'partials/search/np_city_results.html', {
        'cities': cities[:50], 'more': len(cities) > 50, 'text': text, 'short': len(text) < 2})


@login_required(login_url='login')
@require_POST
def search_np_address(request):
    """Відділення або вулиці вибраного міста."""
    text = request.POST.get('search', '').strip()
    doors = request.POST.get('recipientType') == 'Doors'
    city_ref = request.POST.get('np-cityref')
    rows, error = [], ''
    short = doors and len(text) < 2
    if city_ref and not short:
        rows, error = search_addresses(city_ref, 'Doors' if doors else 'Warehouse', text)
    return render(request, 'partials/search/np_address_results.html', {
        'rows': rows, 'error': error, 'text': text, 'short': short, 'doors': doors, 'more': len(rows) >= SEARCH_LIMIT})


@login_required(login_url='login')
@require_POST
def np_address_step(request):
    """Крок вибору: місто → відділення/вулиця → підтвердження. Зміна типу скидає вибрану адресу, але не місто."""
    step = request.POST.get('step')
    city = None if step == 'city' else find_city(request.POST.get('cityRef') or request.POST.get('np-cityref'))
    address = None
    if city and request.POST.get('streetRef'):
        address = {'ref': request.POST['streetRef'], 'name': request.POST.get('streetName', '').strip()}
    return render(request, 'partials/search/np_address_step.html', {
        'city': city, 'address': address, 'doors': request.POST.get('recipientType') == 'Doors',
        'focus': request.headers.get('HX-Trigger-Name') != 'recipientType',
    })


@team_only
def delete_my_np_sender_place(request):
    del_sender_place_id = request.POST.get('del_sender_place_id')
    if not str(del_sender_place_id or '').isdecimal():
        return HttpResponse(status=400)
    SenderNPPlaceInfo.objects.filter(id=del_sender_place_id).delete()
    return HttpResponse(status=200)

def fetch_np_status(documents: List[Dict]) -> Dict:
    """
    Запит до API Нової Пошти TrackingDocument.getStatusDocuments.

    `documents` — список елементів виду ``{'DocumentNumber': '…', 'Phone': '…'}``
    (одне замовлення або багато накладних за один HTTP-запит).
    """
    params = {
        "apiKey": settings.NOVA_POSHTA_API_KEY,
        "modelName": "TrackingDocument",
        "calledMethod": "getStatusDocuments",
        "methodProperties": {
            "Documents": documents
        }
    }

    try:
        response = requests.post(settings.NOVA_POSHTA_API_URL, json=params, timeout=20)
        return response.json()
    except Exception as e:
        logger.error(f"Error fetching NP status: {str(e)}")
        return {"data": []}


def _np_date(value, source_format):
    """Дата з відповіді НП у вигляді дд.мм.рррр гг:хв; порожня або незрозуміла — ''."""
    try:
        return datetime.datetime.strptime(value or '', source_format).strftime('%d.%m.%Y %H:%M')
    except (TypeError, ValueError):
        return ''


def _apply_np_tracking_row(obj: Dict, order: Order, user_who_created_document) -> None:
    """Один рядок відповіді getStatusDocuments → оновлення StatusNPParselFromDoucmentID."""
    number = str(obj["Number"])
    sender = obj.get("WarehouseSender") or ''
    if user_who_created_document:
        sender = f'{user_who_created_document.first_name}, {user_who_created_document.last_name}, {sender}'

    status_data = {
        "status_code": obj["StatusCode"],
        "status_desc": obj["Status"],
        "counterpartyRecipientDescription": obj.get("CounterpartyRecipientDescription"),
        "documentWeight": obj.get("DocumentWeight"),
        "factualWeight": obj.get("FactualWeight"),
        "payerType": obj.get("PayerType"),
        "seatsAmount": obj.get("SeatsAmount"),
        "phoneRecipient": obj.get("PhoneRecipient"),
        "scheduledDeliveryDate": _np_date(obj.get("ScheduledDeliveryDate"), '%d-%m-%Y %H:%M:%S'),
        "documentCost": obj.get("DocumentCost"),
        "paymentMethod": obj.get("PaymentMethod"),
        "warehouseSender": sender,
        "dateCreated": _np_date(obj.get("DateCreated"), '%d-%m-%Y %H:%M:%S'),
        "dateScan": _np_date(obj.get("DateScan"), '%H:%M %d.%m.%Y'),
        "actualDeliveryDate": _np_date(obj.get("ActualDeliveryDate"), '%Y-%m-%d %H:%M:%S'),
        "recipientDateTime": _np_date(obj.get("RecipientDateTime"), '%d.%m.%Y %H:%M:%S'),
        "recipientAddress": obj.get("RecipientAddress"),
        "recipientFullNameEW": obj.get("RecipientFullNameEW"),
        "cargoDescriptionString": obj.get("CargoDescriptionString"),
        "announcedPrice": obj.get("AnnouncedPrice"),
    }
    with transaction.atomic():
        # блокування накладної: одночасні оновлення не створять двох статусів,
        # а запізніла відповідь не поверне статус уже видаленої накладної
        if not NPDeliveryCreatedDetailInfo.objects.select_for_update().filter(
                document_id=number, for_order_id=order.id).first():
            return
        StatusNPParselFromDoucmentID.objects.update_or_create(
            docNumber=number, for_order_id=order.id, defaults=status_data)


def process_status_data_multi(
    data: Dict,
    order_by_document_key: Dict[str, Order],
    user_created_by_document_key: Dict[str, Any],
) -> None:
    """
    Відповідь НП → статуси в БД. Накладні можуть бути з різних замовлень; ключі мап — номер накладної.
    Помилка в одній накладній не заважає решті.
    """
    for obj in data.get("data") or []:
        try:
            number = str(obj["Number"])
            order = order_by_document_key.get(number)
            if order is None:
                logger.warning("NP batch: немає прив’язки замовлення для накладної %s", number)
                continue
            _apply_np_tracking_row(obj, order, user_created_by_document_key.get(number))
        except Exception:
            logger.exception("NP tracking: не вдалося обробити рядок відповіді")


NP_GET_STATUS_DOCUMENTS_CHUNK_SIZE = 100


def _np_tracking_refresh_cache_key(order: Order) -> str:
    # Остання накладна — частина ключа: після створення нової пауза не діє і її статус видно одразу
    # (кеш у кожного процесу свій, тому просто стерти ключ не можна).
    last_id = order.npdeliverycreateddetailinfo_set.order_by('-id').values_list('id', flat=True).first()
    return f'np_order_tracking_refresh:{order.id}:{last_id}'


def np_tracking_refresh_on_cooldown(order: Order) -> bool:
    """True, якщо для замовлення нещодавно вже був запит до API НП (lazy HTMX)."""
    return cache.get(_np_tracking_refresh_cache_key(order)) is not None


def mark_np_tracking_refreshed(order: Order) -> None:
    timeout = getattr(settings, 'NP_ORDER_TRACKING_REFRESH_COOLDOWN_SECONDS', 600)
    cache.set(_np_tracking_refresh_cache_key(order), 1, timeout=timeout)


def _collect_documents_for_orders_batch(
    orders: List[Order],
) -> Tuple[List[Dict], Dict[str, Order], Dict[str, Any]]:
    """
    Накладні замовлень, статус яких ще може змінитися, + мапи «номер → замовлення / автор».
    Дубль номера накладної (різні замовлення) — береться перше входження.
    """
    documents_out: List[Dict] = []
    order_by_doc: Dict[str, Order] = {}
    user_by_doc: Dict[str, Any] = {}
    for order in orders:
        for document in order.waybills():
            number = document.document_id
            if document.status_code in FINAL_STATUS_CODES or number in order_by_doc:
                continue
            documents_out.append(tracking_query(document))
            order_by_doc[number] = order
            user_by_doc[number] = document.userCreated
    return documents_out, order_by_doc, user_by_doc


def refresh_np_tracking_for_orders_batch(orders: Iterable[Order]) -> None:
    """
    Один або кілька викликів ``fetch_np_status`` для набору замовлень (чанки по
    ``NP_GET_STATUS_DOCUMENTS_CHUNK_SIZE``), потім оновлення записів у БД.
    """
    orders_list = list(orders)
    documents, order_by_doc, user_by_doc = _collect_documents_for_orders_batch(orders_list)
    if not documents:
        return

    for start in range(0, len(documents), NP_GET_STATUS_DOCUMENTS_CHUNK_SIZE):
        chunk = documents[start:start + NP_GET_STATUS_DOCUMENTS_CHUNK_SIZE]
        payload = fetch_np_status(chunk)
        process_status_data_multi(payload, order_by_doc, user_by_doc)

def np_tracking_finished(order: Order) -> bool:
    """True, якщо статуси всіх накладних замовлення остаточні й оновлювати більше нічого."""
    waybills = order.waybills()
    return bool(waybills) and all(document.status_code in FINAL_STATUS_CODES for document in waybills)


def get_parsels_status_data(order: Order) -> QuerySet:
    """Статуси накладних замовлення в порядку їх появи."""
    return order.statusnpparselfromdoucmentid_set.order_by('id')


def get_np_delivery_details(
    order: Order,
    *,
    respect_refresh_cooldown: bool = False,
) -> Tuple[QuerySet, bool]:
    """
    Оновити статуси НП у БД (за потреби) і повернути збережені рядки.

    Запитуємо всі накладні, крім тих, чий статус уже остаточний.
    ``respect_refresh_cooldown=True`` — для lazy HTMX: не викликати API НП частіше
    ніж ``NP_ORDER_TRACKING_REFRESH_COOLDOWN_SECONDS`` (за замовчуванням 10 хв)
    на одне замовлення, незалежно від користувача.
    """
    if respect_refresh_cooldown and np_tracking_refresh_on_cooldown(order):
        logger.debug('NP tracking API skipped (cooldown) for order %s', order.id)
    else:
        if respect_refresh_cooldown:
            mark_np_tracking_refreshed(order)
        refresh_np_tracking_for_orders_batch([order])
    return get_parsels_status_data(order), np_tracking_finished(order)

# Код 1 — посилку ще не передали НП: її можуть забрати й після закриття замовлення,
# тому автоматично видаляємо таку накладну лише через кілька днів після створення.
NP_UNSENT_DOCUMENT_DELETE_AFTER = datetime.timedelta(days=3)


def _is_unsent_np_document_expired(parcel: StatusNPParselFromDoucmentID) -> bool:
    """Чи минула затримка від створення накладної. Якщо дата невідома — ні (не видаляємо)."""
    try:
        created = datetime.datetime.strptime(parcel.dateCreated or '', '%d.%m.%Y %H:%M')
    except ValueError:
        logger.warning("NP document %s: unknown creation date %r", parcel.docNumber, parcel.dateCreated)
        return False
    now = timezone.localtime().replace(tzinfo=None)
    return now - created >= NP_UNSENT_DOCUMENT_DELETE_AFTER


def delete_np_documents_of_closed_order(order: Order) -> int:
    """
    Видалити накладні закритого замовлення зі статусами ``NP_DELETABLE_STATUS_CODES``.

    Рішення приймаємо лише за щойно отриманою відповіддю НП: якщо API не відповів або не
    повернув накладну, її не чіпаємо. Для коду 1 діє затримка
    ``NP_UNSENT_DOCUMENT_DELETE_AFTER``. Повертає кількість видалених накладних.
    """
    documents = [document for document in order.waybills() if document.status_code not in FINAL_STATUS_CODES]
    if not documents:
        return 0
    data = fetch_np_status([tracking_query(document) for document in documents])
    process_status_data_multi(
        data, {document.document_id: order for document in documents},
        {document.document_id: document.userCreated for document in documents})
    fresh_codes = {str(obj["Number"]): str(obj["StatusCode"]) for obj in data.get("data") or []}

    deleted = 0
    for document in order.waybills():
        code = fresh_codes.get(document.document_id)
        if code not in NP_DELETABLE_STATUS_CODES or document.tracking is None:
            continue
        if code == '1' and not _is_unsent_np_document_expired(document.tracking):
            logger.info(
                "NP document %s for closed order %s kept: not sent yet, created %s",
                document.document_id, order.id, document.tracking.dateCreated,
            )
            continue
        error = delete_waybill(document)
        if error:
            logger.error(
                "Failed to delete NP document %s for closed order %s (status code %s): %s",
                document.document_id, order.id, code, error,
            )
            continue
        deleted += 1
        logger.info(
            "Deleted NP document %s for closed order %s (status code %s)",
            document.document_id, order.id, code,
        )
    return deleted


def complete_all_orders_with_np_status_code():
    """Process orders sequentially"""
    # Create a handler based on environment
    if settings.DEBUG:
        # In development, use a file handler
        handler = logging.FileHandler('np_status_updates.log')
        handler.setLevel(logging.INFO)
        
        # Create a formatter
        formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
        handler.setFormatter(formatter)
        
        # Add the handler to the logger
        logger.addHandler(handler)
    
    logger.info("Starting evening task execution")
    
    try:
        # Незавершені з NP-накладною, або завершені зі скасованою накладною (status_code=2)
        # чи з накладною, яку треба видалити (NP_DELETABLE_STATUS_CODES)
        orders = Order.objects.filter(
            Q(isComplete=False, npdeliverycreateddetailinfo__isnull=False)
            | Q(statusnpparselfromdoucmentid__status_code__in=('2', *NP_DELETABLE_STATUS_CODES)),
        ).distinct()
        logger.info(f"Found {orders.count()} orders to process")
        
        # Create a list to store order details for the final log
        order_details_list = []
        
        # Process each order sequentially
        for order in orders:
            try:
                logger.info(f"Processing order ID: {order.id}")
                get_np_delivery_details(order)
                
                for document in order.waybills():
                    if document.status_code == '2':   # видалена в НП
                        error = delete_waybill(document)
                        logger.info("Order %s: NP document %s (status code 2): %s",
                                    order.id, document.document_id, error or 'deleted')

                waybills = order.waybills()
                user_sent = waybills[0].userCreated if waybills else None
                codes = [document.status_code for document in waybills]
                logger.info(f"Order {order.id}: user sent: {user_sent}, status codes: {codes}, info: {order}")
                order_details_list.append({
                    "order_id": order.id,
                    "user_sent": str(user_sent),
                    "status_code": ', '.join(code or '—' for code in codes) or "No status",
                    "order_info": str(order)
                })

                if order.isComplete:
                    deleted_count = delete_np_documents_of_closed_order(order)
                    logger.info(f"Closed order {order.id}: deleted {deleted_count} NP document(s)")
                elif codes and all(code.isdigit() and int(code) > 3 for code in codes):
                    update_order_status_core(order.id, user_sent)
                    logger.info(f"Successfully updated status for order {order.id}")
                else:
                    # закриваємо, лише коли НП прийняла всі накладні замовлення
                    logger.info("No action for order %s: not all documents are handed over", order.id)

                # Add a small delay between orders to prevent overwhelming the database
                time.sleep(0.5)
                
            except Exception as e:
                logger.error(f"Error processing order {order.id}: {str(e)}")
            
            logger.info("="*100)
        
        current_time = timezone.localtime(timezone.now())
        logger.info(f"Evening task completed at {current_time}")
        logger.info("="*100)
        
        # Format the order details list for the final log
        order_details_log = "Order Details:\n"
        for detail in order_details_list:
            order_details_log += f"Order {detail['order_id']}:\n"
            order_details_log += f"  - User sent: {detail['user_sent']}\n"
            order_details_log += f"  - Status code: {detail['status_code']}\n"
            order_details_log += f"  - Order info: {detail['order_info']}\n"
            order_details_log += "  " + "="*50 + "\n"
        
        logger.info(
            "NP status update task completed at %s. Processed %s orders.\n%s",
            current_time,
            orders.count(),
            order_details_log,
        )

    except Exception as e:
        logger.error(f"Error in complete_all_orders_with_np_status_code: {str(e)}")
    finally:
        # Remove the handler to avoid duplicate logs in future runs
        if settings.DEBUG and 'handler' in locals():
            logger.removeHandler(handler)

@client_sees_only_own(Order, 'order_id')
def np_delivery_detail_info_for_order(request, order_id):
    """
    View function to handle NP delivery detail info requests
    """
    order = Order.objects.get(id=order_id)
    get_np_delivery_details(order, respect_refresh_cooldown=True)
    response = render(request, 'partials/delivery/np_delivery_info_in_list_of_orders.html',
                     {'waybills': order.waybills()})
    trigger_client_event(response, f'np_create_ID_button_subscribe{order_id}', {})
    
    return response


def _user_can_np_uncompleted_modal(request):
    return request.user.is_authenticated and (
        getattr(request.user, 'is_staff', False)
        or request.user.groups.filter(name='empl').exists()
    )


@login_required(login_url='login')
def orders_np_uncompleted_modal_body(request):
    """
    Тіло модалки «незавершені НП».

    Без ``?refresh=1``: лише дані з БД + прапорець ``refresh_pending`` (клієнт показує
    лоадінг згори й одразу таблицю).

    З ``?refresh=1``: батч ``refresh_np_tracking_for_orders_batch``, потім та сама таблиця
    з оновленими статусами (без смуги очікування).
    """
    if not _user_can_np_uncompleted_modal(request):
        return HttpResponse(
            '<p class="text-danger small mb-0">Немає доступу.</p>',
            status=403,
        )

    orders_list = list(
        queryset_orders_with_uncompleted_np_tracking().select_related(
            'place',
            'place__city_ref',
        )
    )

    do_refresh = request.GET.get('refresh') in ('1', 'true', 'yes')
    if do_refresh:
        try:
            refresh_np_tracking_for_orders_batch(orders_list)
        except Exception:
            logger.exception('orders_np_uncompleted_modal_body: batch NP refresh failed')

    rows = []
    for order in orders_list:
        rows.append({'order': order, 'waybills': order.waybills()})

    refresh_pending = not do_refresh

    return render(
        request,
        'partials/np/np_uncompleted_orders_modal_body.html',
        {
            'rows': rows,
            'refresh_pending': refresh_pending,
        },
    )


@client_sees_only_own(Order, 'order_id')
def np_create_ID_button_subscribe(request, order_id):
    order = _order_singleton_for_card(order_id)
    if order is None:
        return HttpResponse(status=404)
    return render(request, 'partials/delivery/np_create_ID_button.html', {'order': order})


@client_sees_only_own(Order, 'order_id')
def orderCellUpdateNPStatus(request, order_id):
    order = _order_singleton_for_card(order_id)
    if order is None:
        return HttpResponse(status=404)
    return render(request, 'partials/orders/order_preview_cel.html', {'order': order})
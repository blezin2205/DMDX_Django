import datetime
from django.shortcuts import render, get_object_or_404, redirect
from django.views.decorators.http import require_POST, require_http_methods
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect, HttpResponse, HttpResponseForbidden
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from .decorators import unauthenticated_user, allowed_users
from .access import client_sees_only_own, team_only, visible_to
from .np_waybills import delete_waybill, unsent_waybills
from .np_address import address_from_post, np_call
from .cart_checkout import (
    book_order_cart, checkout_order_cart, checkout_preorder_cart, find_place, open_preorders,
    order_cart_rows, order_targets, preorder_cart_rows,
)
from .generate_order import ORDER_COMMENT_MAX, GenerateOrderError, build_rows, create_booking, create_order
from .models import *
from .serializers import *
from datetime import date
from django.contrib.auth import authenticate, login, logout
from .filters import *
from .forms import *
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
import json
from django.core.paginator import Paginator
from django.db.models import *
from io import BytesIO
from django.http import HttpResponse
from django.template.loader import get_template
from xhtml2pdf import pisa
from django.conf import settings
from collections import defaultdict
import os
from django_htmx.http import trigger_client_event
from django.contrib import messages
import requests
import csv
from django.db.models import Sum, F, Exists, OuterRef, Max, Case, When, Value, IntegerField, Q, BooleanField, Avg, Count
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile
from django.template.loader import render_to_string
from django.db import transaction
from .analytics import PreorderAnalytics, build_orders_analytics, build_preorders_analytics, build_supply_statistics, build_clients_info_analytics, bulk_predict_next_order_dates
from .query_utils import related_count_subquery, devices_list_queryset, servicenotes_list_queryset, places_for_filter_queryset, place_choice_label, orders_with_unsent_np_document, uk_sort_key
from .topbar_cart_counts import topbar_cart_count_context
from .home_table_display import HOME_TABLE_DISPLAY_JS_TO_MODEL, home_table_display_settings_for_user
from django.utils import timezone, translation
from urllib.parse import urlencode, urlparse
from .excel_sheets.excel_views import (
    _group_order_supplies_for_display,
    export_child_supplies_xlsx,
    export_selected_orders_to_xlsx,
    generate_list_of_xls_from_preorders_list,
)


# @login_required(login_url='login')
# @allowed_users(allowed_roles=['admin'])
# def receive_and_load_new_supplies_order(request):

_APP_SETTINGS_TOGGLE_FIELDS = frozenset(AppSettingsForm.Meta.fields)


@login_required(login_url='login')
@require_POST
def home_table_display_toggle(request):
    field_key = request.POST.get('field')
    model_field = HOME_TABLE_DISPLAY_JS_TO_MODEL.get(field_key)
    if not model_field:
        return HttpResponse(status=400)
    raw = str(request.POST.get('value', '')).lower()
    value = raw in ('true', '1', 'on', 'yes')
    obj = request.user.get_app_settings()
    setattr(obj, model_field, value)
    obj.save(update_fields=[model_field])
    return HttpResponse(status=204)


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
@require_POST
def app_settings_toggle(request):
    field = request.POST.get('field')
    if field not in _APP_SETTINGS_TOGGLE_FIELDS:
        return HttpResponse(status=400)
    raw = str(request.POST.get('value', '')).lower()
    value = raw in ('true', '1', 'on', 'yes')
    obj = request.user.get_app_settings()
    setattr(obj, field, value)
    obj.save(update_fields=[field])
    return HttpResponse(status=204)


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
def app_settings(request):
    return render(request, 'supplies/settings/app_settings.html', {
        'form': AppSettingsForm(instance=request.user.get_app_settings()),
        'title': 'Налаштування',
        'sender_places_count': request.user.sender_np_places.count(),
    })


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
def np_info_table_sync_for_user(request):
    """Від чийого імені користувач створює накладні: контактна особа відправника в НП."""
    user = request.user
    contacts, error = np_call('Counterparty', 'getCounterpartyContactPersons', {'Ref': settings.NOVA_POSHTA_SENDER_DMDX_REF})
    for contact in contacts:
        contact['name'] = ' '.join(filter(None, (contact.get(key) for key in ('LastName', 'FirstName', 'MiddleName'))))

    if request.method == 'POST':
        chosen = next((contact for contact in contacts if contact.get('Ref') == request.POST.get('np_ref')), None)
        if chosen:
            user.np_contact_sender_ref = chosen['Ref']
            user.save(update_fields=['np_contact_sender_ref'])
            messages.success(request, f'Контактну особу збережено: {chosen["name"]}.')
        elif not error:
            messages.error(request, 'Такої контактної особи в Новій Пошті вже немає. Виберіть зі списку.')
        else:
            messages.error(request, 'Вибір не збережено.')

    known = any(contact.get('Ref') == user.np_contact_sender_ref for contact in contacts)
    return render(request, 'supplies/nova_poshta/np_info_table_sync_for_user.html', {
        'title': 'Контактна особа відправника',
        'contacts': contacts, 'np_error': error,
        'current_ref': user.np_contact_sender_ref,
        'current_lost': bool(contacts and user.np_contact_sender_ref and not known),
    })


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
def chartOfSoldSupplies(request):

    # sups = SupplyInOrder.objects.filter(generalSupply__isnull=False, generalSupply__category_id=1).values(
    #     'generalSupply'
    # ).annotate(
    #     total_count_in_order=Sum('count_in_order')
    # ).order_by(
    #     'generalSupply'
    # )

    # supply_in_order_list = []
    # for sup in sups:
    #     general_supply_id = sup['generalSupply']
    #     total_count_in_order = sup['total_count_in_order']
    #     supply_in_order = SupplyInOrder.objects.filter(generalSupply_id=general_supply_id).first()
    #     supply_in_order.count_in_order = total_count_in_order
    #     supply_in_order_list.append(supply_in_order)

    # # supply_in_order_list = sorted(supply_in_order_list, key=lambda x: x.count_in_order)
    # fig = px.bar(
    #     x=[item.generalSupply.name for item in supply_in_order_list],
    #     y=[item.count_in_order for item in supply_in_order_list],
    #     title="Supplies in Orders",
    #     labels={'x': 'name', 'y': 'count'}
    # )

    # fig.update_layout(title={
    #     'font_size': 22,
    #     'xanchor': 'center',
    #     'x': 0.5
    # })

    # chart = fig.to_html()
    context = {}
    return render(request, "supplies/misc/chart-sold.html", context)

@login_required(login_url='login')

def countCartItemsHelper(request):
    """Повні лічильники для явних викликів (не context processor)."""
    return topbar_cart_count_context(request)['cartCountData']

@login_required(login_url='login')
@client_sees_only_own(Device, 'device_id')
def full_image_view_for_device_image(request, device_id):
    device = get_object_or_404(Device, id=device_id)
    return render(request, 'supplies/devices/full_image_view_for_device_image.html', {'device': device})


def countOnHoldMake(request):
    supps = Supply.objects.all()

    for supp in supps:
        if not supp.countOnHold:
            supp.countOnHold = 0
            supp.save(update_fields=['countOnHold'])

    return redirect('/')


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
def deleteSupply(request, suppId):
    prodId = suppId

    supp = Supply.objects.get(id=prodId)
    supp.delete()

    next = request.POST.get('nextDelete')
    print(next)
    return HttpResponseRedirect(next)


@team_only
@require_POST
def delete_order_waybill(request, waybill_id):
    """Видалити одну накладну НП замовлення."""
    document = NPDeliveryCreatedDetailInfo.objects.select_related('userCreated').filter(pk=waybill_id).first()
    error = delete_waybill(document) if document else ''   # уже видалено — мета досягнута
    if error:
        return JsonResponse({'error': f'Накладну №{document.document_id} не видалено. {error}'}, status=409)
    return JsonResponse({'success': True})


@login_required(login_url='login')
@client_sees_only_own(SupplyInOrder, 'del_sup_id')
def deleteSupplyInOrder(request):
    prodId = request.POST.get('del_sup_id')
    suppInOrder = SupplyInOrder.objects.get(id=prodId)
    for_order = suppInOrder.supply_for_order

    if suppInOrder.supply_in_booked_order:
        suppInOrder.supply_in_booked_order.countOnHold -= suppInOrder.count_in_order
        suppInOrder.supply_in_booked_order.save(update_fields=['countOnHold'])
    elif suppInOrder.hasSupply():
        supp_for_supp_in_order = suppInOrder.supply
        supp_for_supp_in_order.countOnHold -= suppInOrder.count_in_order
        supp_for_supp_in_order.save(update_fields=['countOnHold'])

    # for_preorder = suppInOrder.supply_for_order.for_preorder or None
    #
    # if for_preorder:
    #     sup_in_preorder = for_preorder.supplyinpreorder_set.get(generalSupply=suppInOrder.generalSupply)
    #     sup_in_preorder.count_in_order_current -= suppInOrder.count_in_order
    #     if sup_in_preorder.count_in_order_current >= sup_in_preorder.count_in_order:
    #         sup_in_preorder.state_of_delivery = 'Complete'
    #     elif sup_in_preorder.count_in_order_current != 0 and sup_in_preorder.count_in_order_current < sup_in_preorder.count_in_order:
    #         sup_in_preorder.state_of_delivery = 'Partial'
    #     else:
    #         sup_in_preorder.state_of_delivery = 'Awaiting'
    #
    #     sup_in_preorder.save(update_fields=['count_in_order_current', 'state_of_delivery'])

    if for_order.supplyinorder_set.count() == 0:
       for_order.delete()
    else:
        suppInOrder.delete()

    return HttpResponse(status=200)


@login_required(login_url='login')
def add_preorder_general_to_preorder(request, prodId):
    user = request.user
    suggested_quantity = request.POST.get('suggested_quantity')  # Fixed parameter name
    place_id = request.POST.get('place_id')
    general_supply = get_object_or_404(GeneralSupply, id=prodId)
    quantity = suggested_quantity if suggested_quantity else 1
    place = None
    if place_id:
       # клієнт — лише для своєї організації
       place = get_object_or_404(visible_to(user, Place.objects.all()), id=place_id)
       preorderInCart = PreorderInCart.objects.filter(userCreated=user, isComplete=False).first()
       if preorderInCart:
          if preorderInCart.place:
             if preorderInCart.place != place:
                return HttpResponse('Спочатку завершіть створену корзину передзамовлення для організації: \n' + preorderInCart.place.name + ' ' + preorderInCart.place.city_ref.name , status=400)
          else:
            return HttpResponse('Спочатку завершіть створену корзину передзамовлення', status=400)    
       else:
            preorderInCart = PreorderInCart.objects.create(userCreated=user, isComplete=False, place=place)
    else:
       preorderInCart, created = PreorderInCart.objects.get_or_create(userCreated=user, isComplete=False)
       
    try:
        suppInCart = SupplyInPreorderInCart.objects.get(
                                        supply_for_order=preorderInCart,
                                        general_supply=general_supply)
        suppInCart.count_in_order += 1
        suppInCart.save(update_fields=['count_in_order'])
    except:
        suppInCart = SupplyInPreorderInCart(count_in_order=quantity,
                                            supply_for_order=preorderInCart,
                                            general_supply=general_supply)
        suppInCart.save()

    countInPreorder = suppInCart.count_in_order
    response = render(request, 'partials/cart/add_precart_button_general.html',
                      {'el': general_supply, 'countInPreCart': countInPreorder, 'place_id': place_id})
    trigger_client_event(response, 'subscribe_precart', {})
    return response

# @login_required(login_url='login')
# def preorder_general_supp_buttons(request, prodId):
#     user = request.user
#
#     supply = Supply.objects.get(id=prodId)
#     preorder, created = PreorderInCart.objects.get_or_create(userCreated=user, isComplete=False)
#     suppInCart = SupplyInPreorderInCart(
#         supply=supply,
#         supply_for_order=preorder,
#         lot=supply.supplyLot,
#         date_expired=supply.expiredDate,
#         date_created=supply.dateCreated)
#
#     suppInCart.count_in_order = (suppInCart.count_in_order + 1)
#     suppInCart.save()
#
#     # elif action == 'add-general':
#     #     general_supply = GeneralSupply.objects.get(id=prodId)
#     #
#     #     preorder, created = PreorderInCart.objects.get_or_create(userCreated=user, isComplete=False)
#     #     suppInCart = SupplyInPreorderInCart(id=general_supply.id,
#     #             supply_for_order=preorder,
#     #             general_supply=general_supply)
#     #
#     #     suppInCart.count_in_order = (suppInCart.count_in_order + 1)
#     #     suppInCart.save()
#
#     return JsonResponse('Item was added', safe=False)


@login_required(login_url='login')
def preorder_supp_buttons(request, supp_id):
    user = request.user
    print(supp_id)

    supply = Supply.objects.get(id=supp_id)
    preorder, created = PreorderInCart.objects.get_or_create(userCreated=user, isComplete=False)

    try:
        suppInCart = SupplyInPreorderInCart.objects.get(supply=supply, supply_for_order=preorder, lot=supply.supplyLot)

    except:

        suppInCart = SupplyInPreorderInCart(
            supply=supply,
            supply_for_order=preorder,
            lot=supply.supplyLot,
            date_expired=supply.expiredDate,
            date_created=supply.dateCreated)

    suppInCart.count_in_order = (suppInCart.count_in_order + 1)
    suppInCart.save()

    countInPreCart = suppInCart.count_in_order
    deltaCountOnHold = supply.count - (supply.countOnHold + supply.preCountOnHold) == 0
    deltaCountOnCart = supply.count - (supply.countOnHold + supply.preCountOnHold) - countInPreCart == 0

    response = render(request, 'supplies/orders/preorder_detail_list_item.html', {'el': gen_sup_in_preorder, 'order': gen_sup_in_preorder.supply_for_order})
    trigger_client_event(response, 'subscribe_precart', {})
    return response


@login_required(login_url='login')
def updateItem(request, supp_id):
    user = request.user
    supply = Supply.objects.get(id=supp_id)

    order, created = OrderInCart.objects.get_or_create(userCreated=user, isComplete=False)

    try:
        suppInCart = SupplyInOrderInCart.objects.get(id=supp_id, supply=supply, supply_for_order=order,
                                                     lot=supply.supplyLot,
                                                     date_expired=supply.expiredDate)
    except:
        suppInCart = SupplyInOrderInCart(id=supp_id,
                                         supply=supply,
                                         supply_for_order=order,
                                         lot=supply.supplyLot,
                                         date_expired=supply.expiredDate,
                                         date_created=supply.dateCreated)

    suppInCart.count_in_order = (suppInCart.count_in_order + 1)
    suppInCart.save()

    if suppInCart.count_in_order <= 0:
        suppInCart.delete()

    response = render(request, 'partials/cart/add_cart_button.html',
                      {'supp': supply})
    trigger_client_event(response, 'subscribe', {})
    return response


def updateCartItemCount(request):
    hx_current_url = request.headers.get('HX-Current-URL', '')
    parsed_url = urlparse(hx_current_url) if hx_current_url else None
    next_url = '/'
    if parsed_url and parsed_url.path:
        is_service_url = parsed_url.path in ('/update-cart-item-count/', '/update-precart-item-count/')
        if not is_service_url:
            next_url = parsed_url.path
            if parsed_url.query:
                next_url = f'{next_url}?{parsed_url.query}'
    return render(
        request,
        'partials/cart/cart-badge.html',
        {'cart_next_url': next_url, **topbar_cart_count_context(request)},
    )


def updatePreCartItemCount(request):
    hx_current_url = request.headers.get('HX-Current-URL', '')
    parsed_url = urlparse(hx_current_url) if hx_current_url else None
    next_url = '/'
    if parsed_url and parsed_url.path:
        is_service_url = parsed_url.path in ('/update-cart-item-count/', '/update-precart-item-count/')
        if not is_service_url:
            next_url = parsed_url.path
            if parsed_url.query:
                next_url = f'{next_url}?{parsed_url.query}'
    return render(
        request,
        'partials/cart/precart-badge.html',
        {'precart_next_url': next_url, **topbar_cart_count_context(request)},
    )


@login_required(login_url='login')
@client_sees_only_own(SupplyInOrder, 'del_sup_id')
def update_order_count(request):
    prodId = request.POST.get('del_sup_id')
    action = request.POST.get('action')
    counter = request.POST.get('counter')

    print('Action', action)
    print('id', prodId)
    print('counter', counter)
    supply = SupplyInOrder.objects.get(id=prodId)
    for_order = supply.supply_for_order

    if action == 'plus':
        if supply.supply_in_booked_order:
            supply.count_in_order += 1
            supply.supply_in_booked_order.countOnHold += 1
            supply.supply_in_booked_order.save(update_fields=['countOnHold'])
            supply.save(update_fields=['count_in_order'])
        elif supply.supply_id:
            supply.count_in_order += 1
            supply.supply.countOnHold += 1
            supply.supply.save(update_fields=['countOnHold'])
            supply.save(update_fields=['count_in_order'])
        else:
            supply.count_in_order += 1
            supply.save(update_fields=['count_in_order'])

    elif action == 'minus':
        if supply.supply_in_booked_order:
            supply.count_in_order -= 1
            supply.supply_in_booked_order.countOnHold -= 1
            supply.supply_in_booked_order.save(update_fields=['countOnHold'])
            supply.save(update_fields=['count_in_order'])
        elif supply.supply_id:
            supply.count_in_order -= 1
            supply.supply.countOnHold -= 1
            supply.supply.save(update_fields=['countOnHold'])
            supply.save(update_fields=['count_in_order'])
        else:
            supply.count_in_order -= 1
            supply.save(update_fields=['count_in_order'])
        if supply.count_in_order <= 0:
            supply.delete()
            return HttpResponse(status=200)
        if for_order.supplyinorder_set.count() == 0:
           for_order.delete()
           return HttpResponse(status=200)

    order_for_row = _order_detail_single(for_order.pk).first() or for_order
    return render(request, 'partials/orders/orderDetail_cell_item_nested_row.html', {
        'el': supply,
        'counter': counter,
        'order': order_for_row,
        'highlighted_sup_id': 0,
    })


@login_required(login_url='login')
def orderTypeDescriptionField(request):
    orderType = request.POST.get('orderType')
    isAgreement = orderType == 'Agreement'
    return render(request, 'partials/orders/orderTypeDescriptionField.html', {'isAgreement': isAgreement})

@login_required(login_url='login')
def orderTypeDescriptionField_for_client(request):
    orderType = request.POST.get('orderType')
    place_id_Selected = request.POST.get('place_id')
    isAddedToExistPreorder = orderType == 'add_to_Exist_preorder'
    print("orderType", orderType)
    preorders = visible_to(request.user, PreOrder.objects.filter(place_id=place_id_Selected)).filter(Q(state_of_delivery='awaiting_from_customer') | Q(state_of_delivery='accepted_by_customer')).order_by('-id')

    return render(request, 'partials/orders/orderTypeDescriptionField_for_client.html', {'isAddedToExistPreorder': isAddedToExistPreorder, 'preorders': preorders})



@login_required(login_url='login')
@require_http_methods(['POST'])
def cart_line(request, kind, item_id):
    """Кількість рядка кошика (count) або його видалення (без count). Порожній кошик видаляється."""
    user = request.user
    if kind == 'order':
        if not user.groups.filter(name__in=['admin', 'empl']).exists():
            raise Http404
        items = SupplyInOrderInCart.objects.all()
    elif kind == 'preorder':
        items = SupplyInPreorderInCart.objects.filter(supply_for_order__userCreated=user)
    else:
        items = BookedSupplyInOrderInCart.objects.filter(
            supply_for_order__in=visible_to(user, BookedOrderInCart.objects.all()))
    item = get_object_or_404(items.select_related('supply_for_order'), pk=item_id)
    cart = item.supply_for_order
    count = request.POST.get('count')
    if count is None:
        item.delete()
        empty = not items.filter(supply_for_order=cart).exists()
        if empty:
            cart.delete()
        return JsonResponse({'empty': empty})
    if not count.isdecimal() or not 0 < int(count) <= 1_000_000:
        return JsonResponse({'error': 'Вкажіть кількість більше нуля'}, status=400)
    item.count_in_order = int(count)
    item.save(update_fields=['count_in_order'])
    return JsonResponse({'empty': False})

@team_only
@translation.override('uk')
def registerPage(request):
    """Акаунт клієнта створює лише працівник: форма дає доступ до будь-якої організації."""
    form = CreateUserForm()
    if request.method == 'POST':
        form = CreateUserForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                user = form.save(commit=False)
                user.save()
                # Apply pending relations (places, categories, and client group)
                form.apply_pending_relations(user)
            messages.success(request, f'Акаунт «{user.username}» створено')
            return redirect('auth')

    return render(request, 'auth/register.html', {
        'title': 'Новий акаунт клієнта',
        'form': form})


@unauthenticated_user
def loginPage(request):
    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            return redirect('/')

    return render(request, 'auth/login.html')


@login_required(login_url='login')
def logoutUser(request):
    logout(request)
    return redirect('login')

from itertools import chain
from django_user_agents.utils import get_user_agent

def _home_stock_tabs(filter_data, ordering):
    """Вкладки наявності з кількістю товарів за поточним пошуком і категорією."""
    choices = SupplyFilter.EXIST_CHOICES
    base_data = filter_data.copy()
    base_data.pop('ordering', None)
    base_data.pop('page', None)
    lots = Supply.objects.filter(general_supply_id=OuterRef('pk'))
    today = timezone.now().date()
    counts = SupplyFilter(base_data, queryset=GeneralSupply.objects.all()).qs.aggregate(
        total=Count('pk'),
        exist=Count('pk', filter=Exists(lots)),
        good=Count('pk', filter=Exists(lots.filter(expiredDate__gte=today))),
        expired=Count('pk', filter=Exists(lots.filter(expiredDate__lt=today))),
    )
    tabs = []
    for value, label, count, tone in (
        (choices.В_наявності.value, 'В наявності', counts['exist'], ''),
        (choices.Тільки_придатні.value, 'Придатні', counts['good'], ''),
        (choices.Тільки_прострочені.value, 'Прострочені', counts['expired'], 'danger' if counts['expired'] else ''),
        (choices.Немає_в_наявності.value, 'Немає в наявності', counts['total'] - counts['exist'], ''),
        ('', 'Всі товари', counts['total'], ''),
    ):
        base_data['ordering'] = value
        tabs.append({
            'value': value, 'label': label, 'count': count, 'tone': tone,
            'active': value == ordering, 'query': base_data.urlencode(),
        })
    return tabs


@login_required(login_url='login')
def home(request):
    isClient = request.user.isClient() and not request.user.is_staff
    place = None
    booked_list_exist = False
    if isClient:
        user_places = request.user.place_set.prefetch_related('allowed_categories')
        user_allowed_categories = set()
        for plc in user_places:
            for cat in plc.allowed_categories.all():
                user_allowed_categories.add(cat.id)
        booked_list_exist = SupplyInBookedOrder.objects.filter(
            supply_for_place__in=user_places
        ).exists()
        place = user_places.order_by('id').first()
        html_page = 'supplies/home/home_for_client.html'
        supplies = (
            GeneralSupply.objects.filter(category_id__in=user_allowed_categories)
            .select_related('category')
            .order_by('name')
        )
        suppFilter = ClientSupplyFilter(request.GET, queryset=supplies)
        category = Category.objects.filter(id__in=user_allowed_categories).order_by('name')
        suppFilter.form.fields['category'].queryset = category

    else:
        supplies = GeneralSupply.objects.select_related('category').order_by('name')
        ua = get_user_agent(request)
        if ua.is_mobile:
            html_page = 'supplies/home/home_mobile.html'
        else:
            html_page = 'supplies/home/home_desktop.html'
        filter_get = request.GET.copy()
        if not set(filter_get.keys()) - {'page'}:
            filter_get['ordering'] = SupplyFilter.EXIST_CHOICES.В_наявності.value
        home_ordering = filter_get.get('ordering', '')
        if not home_ordering:
            # django-filter не викликає метод для порожнього значення
            supplies = supplies.prefetch_related(
                Prefetch('general', queryset=Supply.objects.order_by('expiredDate', 'id')))
        suppFilter = SupplyFilter(filter_get, queryset=supplies)
        suppFilter.form.fields['category'].queryset = Category.objects.order_by('name')

    supplies = suppFilter.qs

    paginator = Paginator(supplies, 30)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

#     auth_token = 'b38b9b168929ecd6568ceede5432f2cd7b12d1c8'
#     hed = {'Authorization': 'Bearer ' + auth_token}
#     data = {
#    "recipients": [
#       "380503346204",
#       "380992438918",
#    ],
#    "sms": {
#       "sender": "DIAMEDIX",
#       "text": "Diamedix Top!!!!!!!!"
#    }
# }
#
#     url = 'https://api.turbosms.ua/message/send.json'
#     response = requests.post(url, json=data, headers=hed)
#     print(response)
#     print(response.json())

    # subject = 'welcome to GFG world'
    # message = f'Hi, thank you for registering in geeksforgeeks.'
    # email_from = settings.EMAIL_HOST_USER
    # recipient_list = ['oleksandr.stepanov@diamedix.ro']
    # send_mail(subject, message, email_from, recipient_list)

    context = {
        'title': 'Всі товари',
        'supplies': page_obj,
        'suppFilter': suppFilter,
        'isHome': True,
        'isAll': True,
        'isSupplyStats': False,
        'place': place,
        'booked_list_exist': booked_list_exist,
    }
    if isClient:
        context['home_filtered'] = any(request.GET.get(key) for key in ('search', 'category', 'name', 'ref', 'SMN_code'))
        context['has_categories'] = bool(user_allowed_categories)
    else:
        context['home_table_display'] = home_table_display_settings_for_user(request.user)
        context['title'] = 'Склад'
        context['stock_tabs'] = _home_stock_tabs(filter_get, home_ordering)
        context['home_ordering'] = home_ordering
        context['home_filtered'] = (
            home_ordering != SupplyFilter.EXIST_CHOICES.В_наявності.value
            or any(filter_get.get(key) for key in ('search', 'category', 'name', 'ref', 'SMN_code'))
        )
    return render(request, html_page, context)




import threading


def sendPushMsgPreorder(preorder):
    from .push_notifications import send_push_new_preorder
    t = threading.Thread(target=send_push_new_preorder, args=[preorder], daemon=True)
    t.start()


def cartDetailForClient(request):
    """Кошик передзамовлення користувача: нове передзамовлення (договір) або додавання до наявного."""
    user = request.user
    back_url = _cart_back_url(request, '/')
    cart = PreorderInCart.objects.filter(userCreated=user, isComplete=False).order_by('id').first()
    if cart is None:
        return redirect(back_url)
    if request.method == 'POST' and 'delete' in request.POST:
        cart.delete()
        return redirect(back_url)

    isClient = user.isClient()
    places = visible_to(user, Place.objects.select_related('city_ref')).order_by('city_ref__name', 'name')
    # Кошик може бути вже прив'язаний до організації; у клієнта з однією організацією вибирати нічого.
    only_place = cart.place or (places[0] if isClient and len(places) == 1 else None)
    place = only_place or find_place(user, request.POST.get('place_id'))

    if request.method == 'POST':
        form = OrderInCartForm(request.POST)
        try:
            if place is None:
                raise GenerateOrderError('Виберіть організацію.')
            if not form.is_valid():
                raise GenerateOrderError('Перевірте коментар: він має бути до 300 символів.')
            with transaction.atomic():
                preorder, is_new = checkout_preorder_cart(
                    cart.id, place, request.POST, user,
                    comment=form.cleaned_data['comment'], is_complete=form.cleaned_data['isComplete'])
                if is_new:
                    transaction.on_commit(lambda: sendPushMsgPreorder(preorder))
            return redirect('/preorders')
        except GenerateOrderError as error:
            messages.error(request, str(error))

    posted = request.POST if request.method == 'POST' else None
    return render(request, 'supplies/cart/preorder-cart.html', {
        'title': 'Кошик передзамовлення',
        'cart': cart,
        'rows': preorder_cart_rows(cart, posted),
        'places': places,
        'only_place': only_place,
        'place': place,
        'preorders': open_preorders(place, user) if place and not cart.place else None,
        'posted': request.POST,
        'confirmed': 'isComplete' in posted if posted else True,
        'comment_max': ORDER_COMMENT_MAX,
        'back_url': back_url,
        'isClient': isClient,
    })


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
def add_np_sender_place(request):
    user = request.user
    if request.method == 'POST':
        fields, error = address_from_post(request.POST, settings.NOVA_POSHTA_SENDER_DMDX_REF)
        if error:
            messages.error(request, error)
        elif user.sender_np_places.filter(address_ref_NP=fields['address_ref_NP'], deliveryType=fields['deliveryType']).exists():
            messages.error(request, 'Ця адреса вже є у вашому списку.')
        else:
            place = SenderNPPlaceInfo.objects.create(for_user=user, **fields)
            messages.success(request, f'Адресу збережено: {place}.')
        return redirect('add_np_sender_place')

    return render(request, 'supplies/nova_poshta/add_new_sender_np_place.html', {
        'title': 'Адреси відправника',
        'places': user.sender_np_places.order_by('cityName', 'addressName'),
        'default_place_id': user.np_last_choosed_delivery_place_id,
    })


def _cart_back_url(request, default):
    """Куди веде «назад» із кошика; сам кошик не рахується — після оформлення його вже немає."""
    url = _safe_back_url(request, default)
    return default if urlparse(url).path in (request.path, '/cart-target/order', '/cart-target/preorder') else url


@login_required(login_url='login')
def cart_target(request, kind):
    """Куди додати вміст кошика, коли організацію вибрано: відкриті замовлення або передзамовлення."""
    place = find_place(request.user, request.GET.get('place_id'))
    if kind == 'preorder':
        return render(request, 'partials/cart/_target_preorder.html', {
            'place': place, 'preorders': open_preorders(place, request.user) if place else None,
            'isClient': request.user.isClient()})
    if request.user.isClient():
        raise Http404
    cart = OrderInCart.objects.order_by('id').first()
    return render(request, 'partials/cart/_target_order.html', {
        'place': place, **(order_targets(place, cart) if place and cart else {})})


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
def get_place_for_city_in_import_new_preorder(request):
    city_id = request.GET.get('city')
    try:
        places = Place.objects.filter(city_ref_id=city_id)
    except:
        places = None

    return render(request, 'partials/preorders/choose_place_in_import_new_preorder.html', {'places': places})




def _preorder_rows(order):
    """Рядки передзамовлення з бронню, боргом і партіями — для сторінки, вікна перегляду й оновлення рядка."""
    rows = list(order.supplyinpreorder_set.select_related('generalSupply__category').prefetch_related(
        'supplyinbookedorder_set',
        Prefetch('supplyinorder_set', SupplyInOrder.objects.select_related('supply_for_order').order_by('id')),
    ).order_by('id'))
    for row in rows:
        row.booked = sum(b.count_in_order or 0 for b in row.supplyinbookedorder_set.all())
        row.debt = (row.count_in_order or 0) - row.delivered_count
        row.lots = row.supplyinorder_set.all()
    return rows


def _preorder_totals(rows):
    return {
        'ordered': sum(r.count_in_order or 0 for r in rows),
        'delivered': sum(r.delivered_count for r in rows),
        'debt': sum(max((r.count_in_order or 0) - r.delivered_count, 0) for r in rows),
        'rows_count': len(rows),
    }


def _can_edit_preorder_lines(user, order):
    return bool(order.isAvailableToEdit() or user.is_allow_to_edit_preorder())


def _preorder_page_url(request, order):
    """Сторінка передзамовлення, з якої прийшов запит (разом із її ?next=)."""
    page = urlparse(request.headers.get('HX-Current-URL') or '')
    url = reverse('preorderDetail', kwargs={'order_id': order.id})
    if page.netloc == request.get_host() and page.path.startswith(url):
        return page.path + (f'?{page.query}' if page.query else '')
    return url


def _render_preorder_detail_row_response(request, row_id, preorder):
    preorder.refresh_from_db()
    row = next(r for r in _preorder_rows(preorder) if r.id == row_id)
    response = render(request, 'supplies/orders/preorder_detail_list_item.html', {
        'el': row, 'order': preorder, 'back_url': _preorder_page_url(request, preorder),
        'can_edit': _can_edit_preorder_lines(request.user, preorder),
    })
    return trigger_client_event(response, 'preorderDetailRefreshStatus', {})


def _preorder_row_delete_response(row_id):
    response = HttpResponse(status=200)
    response['HX-Retarget'] = f'#preorder-detail-supply-row-{row_id}'
    response['HX-Reswap'] = 'delete'
    return trigger_client_event(response, 'preorderDetailRefreshStatus', {})


def _adjust_preorder_line_count(gen_sup_in_preorder, delta):
    """
    delta: +1 or -1.
    Повертає (result, preorder, deleted_row_id|None).
    """
    preorder = gen_sup_in_preorder.supply_for_order
    ordered = gen_sup_in_preorder.count_in_order or 0

    if delta < 0:
        if not gen_sup_in_preorder.can_decrement:
            return 'unchanged', preorder, None
        new_count = ordered - 1
        if new_count <= 0:
            deleted_row_id = gen_sup_in_preorder.id
            gen_sup_in_preorder.delete()
            if preorder and preorder.should_track_delivery_status_on_quantity_edit():
                preorder.update_order_state_of_delivery_status()
            return 'deleted', preorder, deleted_row_id
        gen_sup_in_preorder.count_in_order = new_count
    else:
        gen_sup_in_preorder.count_in_order = ordered + 1

    gen_sup_in_preorder.save_count_in_order(update_preorder_status=True)
    return 'updated', preorder, None


def _change_preorder_line(request, delta):
    line = get_object_or_404(
        SupplyInPreorder.objects.select_for_update(of=('self',)).select_related('supply_for_order'),
        id=request.GET.get('el_id'), supply_for_order_id=request.GET.get('for_preorder_id'))
    if not _can_edit_preorder_lines(request.user, line.supply_for_order):
        raise PermissionDenied
    result, preorder, deleted_row_id = _adjust_preorder_line_count(line, delta)
    if result == 'deleted':
        return _preorder_row_delete_response(deleted_row_id)
    return _render_preorder_detail_row_response(request, line.id, preorder)


@login_required(login_url='login')
@client_sees_only_own(PreOrder, 'for_preorder_id')
@transaction.atomic
def minus_from_preorders_detail_general_item(request):
    return _change_preorder_line(request, -1)


@login_required(login_url='login')
@client_sees_only_own(PreOrder, 'for_preorder_id')
@transaction.atomic
def plus_from_preorders_detail_general_item(request):
    return _change_preorder_line(request, 1)


@login_required(login_url='login')
@client_sees_only_own(SupplyInPreorder, 'el_id')
@transaction.atomic
def delete_from_preorders_detail_general_item(request, el_id):
    line = get_object_or_404(SupplyInPreorder.objects.select_for_update(), id=el_id)
    preorder = line.supply_for_order
    if not _can_edit_preorder_lines(request.user, preorder):
        raise PermissionDenied
    line.delete()
    if preorder.should_track_delivery_status_on_quantity_edit():
        preorder.update_order_state_of_delivery_status()
    return _preorder_row_delete_response(el_id)


def sendPushMsgCart(order):
    from .push_notifications import send_push_new_order
    t = threading.Thread(target=send_push_new_order, args=[order], daemon=True)
    t.start()


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
def cartDetail(request):
    """Спільний кошик замовлення: нове замовлення, додавання до відкритого або бронювання."""
    back_url = _cart_back_url(request, '/')
    cart = OrderInCart.objects.order_by('id').first()
    if cart is None:
        return redirect(back_url)
    if request.method == 'POST' and 'delete' in request.POST:
        cart.delete()
        return redirect(back_url)

    place = find_place(request.user, request.POST.get('place_id'))
    if request.method == 'POST':
        form = OrderInCartForm(request.POST)
        try:
            if place is None:
                raise GenerateOrderError('Виберіть організацію.')
            if not form.is_valid():
                raise GenerateOrderError('Перевірте дату відправки й коментар.')
            with transaction.atomic():
                if 'save_as_booked_order' in request.POST:
                    book_order_cart(cart.id, place, request.POST)
                    return redirect(f'/clientsInfo/{place.id}/booked_supplies_list')
                order, is_new = checkout_order_cart(
                    cart.id, place, request.POST, request.user,
                    comment=form.cleaned_data['comment'], date_to_send=form.cleaned_data['dateToSend'])
                if is_new:
                    transaction.on_commit(lambda: sendPushMsgCart(order))
            return redirect('/orders')
        except GenerateOrderError as error:
            messages.error(request, str(error))

    return render(request, 'supplies/cart/cart.html', {
        'title': 'Кошик замовлення',
        'cart': cart,
        'rows': order_cart_rows(cart, request.POST if request.method == 'POST' else None),
        'places': Place.objects.select_related('city_ref').order_by('city_ref__name', 'name'),
        'place': place,
        **(order_targets(place, cart) if place else {}),
        'posted': request.POST,
        'comment_max': ORDER_COMMENT_MAX,
        'back_url': back_url,
    })


def _child_stock_tabs(filter_data, ordering):
    """Вкладки «Списку товарів» з кількістю партій за поточним пошуком і категорією."""
    base_data = filter_data.copy()
    base_data.pop('ordering', None)
    today = timezone.now().date()
    counts = ChildSupplyFilter(base_data, queryset=Supply.objects.all()).qs.aggregate(
        total=Count('pk'),
        good=Count('pk', filter=Q(expiredDate__gte=today)),
        expired=Count('pk', filter=Q(expiredDate__lt=today)),
    )
    tabs = []
    for value, label, count, tone in (
        ('', 'Всі', counts['total'], ''),
        ('onlyGood', 'Придатні', counts['good'], ''),
        ('onlyExpired', 'Прострочені', counts['expired'], 'danger' if counts['expired'] else ''),
        ('dateCreated', 'Нещодавно оновлені', None, ''),
    ):
        base_data['ordering'] = value
        tabs.append({
            'value': value, 'label': label, 'count': count, 'tone': tone,
            'active': value == ordering, 'query': base_data.urlencode(),
        })
    return tabs


@login_required(login_url='login')
def childSupply(request):
    if request.user.isClient() and not request.user.is_staff:
        return redirect('home')
    supplies = (
        Supply.objects.select_related('general_supply', 'general_supply__category')
        .order_by('name')
    )
    suppFilter = ChildSupplyFilter(request.GET, queryset=supplies)
    supplies = suppFilter.qs.select_related('general_supply', 'general_supply__category')

    if 'xls_button' in request.GET:
        export_supplies = supplies.annotate(available_count=ExpressionWrapper(
            F('count') - F('countOnHold'),
            output_field=IntegerField(),
        )).filter(available_count__gt=0).order_by('name')
        return export_child_supplies_xlsx(
            export_supplies,
            'Загальний список товарів (Без броні)',
            suppFilter.qs.count(),
            use_available_count=True,
        )

    if 'all_xls_button' in request.GET:
        return export_child_supplies_xlsx(
            supplies,
            'Загальний список товарів (Всі товари)',
            suppFilter.qs.count(),
        )
    ua = get_user_agent(request)
    child_tpl = (
        'supplies/home/homeChild_mobile.html'
        if ua.is_mobile
        else 'supplies/home/homeChild_desktop.html'
    )
    suppFilter.form.fields['category'].queryset = Category.objects.order_by('name')
    ordering = request.GET.get('ordering', '')
    filter_keys = ('ordering', 'search', 'category', 'name', 'ref', 'supplyLot')
    return render(request, child_tpl,
                  {'title': 'Список товарів', 'supplies': supplies,
                   'suppFilter': suppFilter, 'isHome': True, 'isChild': True, 'isSupplyStats': False,
                   'stock_tabs': _child_stock_tabs(request.GET, ordering),
                   'home_ordering': ordering,
                   'home_filtered': any(request.GET.get(key) for key in filter_keys)})


@login_required(login_url='login')
def supply_statistics(request):
    if request.user.isClient() and not request.user.is_staff:
        return redirect('home')
    return render(
        request,
        'supplies/home/supply_statistics.html',
        {
            'title': 'Статистика товарів',
            'isHome': True,
            'isAll': False,
            'isChild': False,
            'isSupplyStats': True,
        },
    )


@login_required(login_url='login')
def supply_statistics_data(request):
    if request.user.isClient() and not request.user.is_staff:
        return JsonResponse({'error': 'forbidden'}, status=403)
    return JsonResponse(build_supply_statistics(request.user))


def _orders_list_queryset(qs):
    """
    Картки замовлень (order_preview_cel / order_cell): без цього N+1 на place, userCreated,
    related_preorders (count/first/all), npdelivery detail exists, статуси НП.
    """
    status_np_qs = StatusNPParselFromDoucmentID.objects.order_by('id')
    return (
        qs.select_related(
            'userCreated',
            'userSent',
            'place',
            'place__city_ref',
            'place__address_NP',
            'place__worker_NP',
            'for_preorder',
        )
        .annotate(
            card_related_preorders_count=Count('related_preorders', distinct=True),
            has_np_delivery_detail=Exists(
                NPDeliveryCreatedDetailInfo.objects.filter(for_order_id=OuterRef('pk'))
            ),
            has_status_np=Exists(
                StatusNPParselFromDoucmentID.objects.filter(for_order_id=OuterRef('pk'))
            ),
        )
        .prefetch_related(
            'userCreated__groups',
            'related_preorders',
            Prefetch('statusnpparselfromdoucmentid_set', queryset=status_np_qs),
            'npdeliverycreateddetailinfo_set',
        )
    )


def _order_singleton_for_card(order_id):
    return _orders_list_queryset(Order.objects.filter(pk=order_id)).first()


def _order_detail_single(order_id):
    """
    Одне замовлення для orderDetail: методи шаблону isUncompletedPreorderForPlaceExist /
    isForPreorderOrItemHasPreorder та related_preorders.count давали зайві запити.
    """
    uncompleted_pre_qs = PreOrder.objects.filter(place_id=OuterRef('place_id')).filter(
        Q(state_of_delivery='Awaiting')
        | Q(state_of_delivery='Partial')
        | Q(state_of_delivery='accepted_by_customer')
    )
    return _orders_list_queryset(Order.objects.filter(pk=order_id)).annotate(
        has_uncompleted_preorder_for_place=Exists(uncompleted_pre_qs),
        detail_has_preorder_lines=Exists(
            SupplyInOrder.objects.filter(
                supply_for_order_id=OuterRef('pk'),
                supply_in_preorder__isnull=False,
            )
        ),
    )


_ORDER_NP_TRANSIT_STATUS_CODES = [
    '1', '2', '3', '4', '41', '5', '6', '7', '8', '10', '11', '12',
    '101', '102', '103', '104', '105', '106', '111', '112',
]


def _orders_default_ordering():
    return (
        '-isPinned',
        'isComplete',
        'dateToSend',
        Case(
            # Exists, а не JOIN: із кількома накладними замовлення повторювалося б у списку
            When(
                Exists(StatusNPParselFromDoucmentID.objects.filter(
                    for_order_id=OuterRef('pk'), status_code__in=_ORDER_NP_TRANSIT_STATUS_CODES)),
                then=Value(0),
            ),
            default=Value(1),
            output_field=IntegerField(),
        ),
        '-id',
    )


def _orders_base_queryset(user):
    is_client = user.groups.filter(name='client').exists()
    ordering = _orders_default_ordering()
    if is_client:
        qs = Order.objects.filter(place__user=user).order_by(*ordering)
    else:
        qs = Order.objects.all().order_by(*ordering)
    return qs, is_client


def _orders_page_from_filtered(order_filtered, *, page_number=None, skip_pagination=False):
    if skip_pagination:
        return _orders_list_queryset(order_filtered)
    paginator = Paginator(order_filtered, 20)
    orders_page = paginator.get_page(page_number)
    page_ids = [o.pk for o in orders_page.object_list]
    if page_ids:
        annotated_by_id = {
            o.pk: o for o in _orders_list_queryset(Order.objects.filter(pk__in=page_ids))
        }
        orders_page.object_list = [annotated_by_id[pk] for pk in page_ids if pk in annotated_by_id]
    return orders_page


ORDERS_FILTER_FIELDS = (
    'isComplete',
    'for_state_of_client',
    'for_np_delivery_state',
    'for_date_to_send',
    'search_text',
)


def _orders_filter_data(request):
    """Фільтри приходять формою (POST) або з адреси сторінки (GET)."""
    return request.POST or request.GET or None


def _orders_skip_pagination(data):
    """Замовлення в роботі показуємо всі одразу, щоб їх можна було виділити разом."""
    return bool(data) and (
        data.get('isComplete') == '0' or data.get('for_date_to_send') in ('today', 'expired')
    )


def _orders_list_url(base_url, data, page_number=1):
    """Адреса списку з поточними фільтрами: для рядка браузера і для ?next=."""
    params = {key: data.get(key) for key in ORDERS_FILTER_FIELDS if data.get(key)}
    if page_number > 1:
        params['page'] = page_number
    return f'{base_url}?{urlencode(params)}' if params else base_url


def _orders_tabs(orders_qs, data, *, with_deadlines):
    """Вкладки статусів із лічильниками (без урахування пошуку та інших фільтрів)."""
    today = timezone.localdate()
    pending = Q(isComplete=False)
    counts = orders_qs.order_by().aggregate(
        all=Count('pk', distinct=True),
        pending=Count('pk', filter=pending, distinct=True),
        today=Count('pk', filter=pending & Q(dateToSend=today), distinct=True),
        expired=Count('pk', filter=pending & Q(dateToSend__lt=today), distinct=True),
        sent=Count('pk', filter=Q(isComplete=True), distinct=True),
    )
    data = data or {}
    current = (data.get('isComplete') or '', data.get('for_date_to_send') or '')
    tabs = [('Всі', '', '', 'all', '')]
    tabs.append(('В очікуванні', '0', '', 'pending', ''))
    if with_deadlines:
        tabs.append(('Відправити сьогодні', '', 'today', 'today', 'warn'))
        tabs.append(('Прострочені', '', 'expired', 'expired', 'danger'))
    tabs.append(('Відправлені', '1', '', 'sent', ''))
    return [
        {
            'label': label,
            'complete': complete,
            'date': date,
            'count': counts[key],
            'tone': tone if counts[key] else '',
            'active': current == (complete, date),
        }
        for label, complete, date, key, tone in tabs
    ]


@login_required(login_url='login')
def orders(request):
    isClient = request.user.groups.filter(name='client').exists()
    app_settings = request.user.get_app_settings()
    disable_order_confirmation_send_action = app_settings.disable_order_confirmation_send_action
    ordersObj, _ = _orders_base_queryset(request.user)
    pinned_orders = ordersObj.filter(isPinned=True)
    pinned_orders_exists = pinned_orders.exists()
    totalCount = ordersObj.count()
    if isClient:
        title = f'Всі замовлення для {request.user.first_name} {request.user.last_name}. ({totalCount} шт.)'
    else:
        title = f'Всі замовлення. ({totalCount} шт.)'

    filter_data = _orders_filter_data(request)
    orderFilter = OrderFilter(filter_data, queryset=ordersObj)
    order_filtered = orderFilter.qs
    skip_pagination = _orders_skip_pagination(filter_data)
    order_tabs = _orders_tabs(ordersObj, filter_data, with_deadlines=not isClient)
    orders = _orders_page_from_filtered(
        order_filtered,
        page_number=request.GET.get('page'),
        skip_pagination=skip_pagination,
    )

    is_more_then_one_order_exists_for_the_same_place = False
    uncomplete_orders_exists = False
    if not isClient:
        uncomplete_qs = ordersObj.filter(isComplete=False)
        uncomplete_orders_exists = uncomplete_qs.exists()
        is_more_then_one_order_exists_for_the_same_place = (
            uncomplete_qs.values('place_id')
            .annotate(c=Count('id'))
            .filter(c__gt=1, place_id__isnull=False)
            .exists()
        )

        if (
            'uncomplete_orders_complete_all_action' in request.POST
            or 'merge_all_orders_for_the_same_place' in request.POST
        ):
            filtered_orders = list(_orders_list_queryset(uncomplete_qs))
            if 'uncomplete_orders_complete_all_action' in request.POST:
                print('---------------------uncomplete_orders_complete_all_action--------------------------------')
                completed_count = 0
                for order in filtered_orders:
                    try:
                        update_order_status_core(order, request.user)
                        completed_count += 1
                    except Exception as e:
                        print(f"Error completing order {order.id}: {str(e)}")

                return JsonResponse({
                    'message': f'Успішно завершено {completed_count} з {len(filtered_orders)} замовлень',
                    'status': 'success',
                    'completed_count': completed_count,
                    'total_count': len(filtered_orders)
                })

            if 'merge_all_orders_for_the_same_place' in request.POST:
                print('---------------------merge_all_orders_for_the_same_place--------------------------------')
                merged_orders = merge_orders(filtered_orders, request.user)

                if not merged_orders:
                    return JsonResponse({
                        'message': 'Не було об\'єднано жодного замовлення. Для об\'єднання потрібно щонайменше 2 замовлення для однієї організації',
                        'status': 'warning'
                    })

                return JsonResponse({
                    'message': 'Замовлення успішно об\'єднано',
                    'merged_order_ids': [order.id for order in merged_orders],
                    'status': 'success'
                })

    if request.method == 'POST':
        # Вибір один на всі дії; для НП беремо з нього лише замовлення з накладною.
        np_orders = []
        documentsIdFromOrders = []
        if 'print_choosed' in request.POST or 'add_to_register_choosed' in request.POST:
            selected_ids = request.POST.getlist('register_exls_selected_buttons')
            np_orders = list(orders_with_unsent_np_document(ordersObj.filter(pk__in=selected_ids)))
            documentsIdFromOrders = list(
                unsent_waybills().filter(for_order__in=np_orders)
                .order_by('for_order_id', 'id').values_list('ref', flat=True)
            )
            if not documentsIdFromOrders:
                no_documents_message = 'Серед вибраних замовлень немає накладних Нової Пошти, готових до відправки'
                if 'print_choosed' in request.POST:
                    return JsonResponse({'message': no_documents_message, 'status': 'warning'})
                messages.info(request, no_documents_message)
                return redirect('orders')
        for_orders_name_list = [f'№{ordr.id} - {ordr.place}' for ordr in np_orders]
        listToStr = ','.join(map(str, documentsIdFromOrders))
        if 'remove_all_pinned_orders_action' in request.POST:
            if not (request.user.groups.filter(name='empl').exists() or request.user.is_staff):
                return HttpResponseForbidden("You don't have permission to perform this action")
            pinned_orders.update(isPinned=False)
            pinned_orders_exists = pinned_orders.filter(isPinned=True).exists()
            
        if 'print_choosed' in request.POST:
            print('---------------------PRINT CHOOSED --------------------------------')
            np_link_print = settings.NOVA_POSHTA_PRINT_MARKING_MULTIPLE_URL_TEMPLATE.format(
                refs=listToStr,
                api_key=settings.NOVA_POSHTA_API_KEY
            )
            return JsonResponse({
                'url': np_link_print,
                'open_in_new_tab': True
            })

        if 'merge_choosed' in request.POST:
            print('---------------------merge_choosed--------------------------------')
            print(request.POST)
            selected_orders = request.POST.getlist('register_exls_selected_buttons')
            selected_orders = ordersObj.filter(id__in=selected_orders)
            merged_orders = merge_orders(selected_orders, request.user)
            
            if not merged_orders:
                return JsonResponse({
                    'message': 'Не було об\'єднано жодного замовлення. Для об\'єднання потрібно вибрати щонайменше 2 замовлення для однієї організації',
                    'status': 'warning'
                })
                
            # Count how many orders were merged
            total_merged = len(merged_orders)
            total_selected = len(selected_orders)
            
            return JsonResponse({
                'message': f'Замовлення успішно об\'єднано. \n Вибрано {total_selected} замовлень, створено {total_merged} нових об\'єднаних замовлень.',
                'merged_order_ids': [order.id for order in merged_orders],
                'status': 'success'
            })

        if 'export_to_excel_choosed' in request.POST:
            print('---------------------export_to_excel_choosed--------------------------------')
            selected_orders = request.POST.getlist('register_exls_selected_buttons')
            selected_orders = ordersObj.filter(id__in=selected_orders)
            return export_selected_orders_to_xlsx(selected_orders)

        if 'add_to_register_choosed' in request.POST:
            list_of_refs = list(map(str, documentsIdFromOrders))
            params = {
                "apiKey": settings.NOVA_POSHTA_API_KEY,
                "modelName": "ScanSheet",
                "calledMethod": "insertDocuments",
                "methodProperties": {
                    "DocumentRefs": list_of_refs
                }
            }
            data = requests.get(settings.NOVA_POSHTA_API_URL, data=json.dumps(params)).json()
            list_data = data["data"]
            print(data)
            register_Ref = ""
            if list_data:
                register_Ref = list_data[0]["Ref"]
                register_number = list_data[0]["Number"]
                date = list_data[0]["Date"]

                in_list = []
                for obj in list_data[0]["Success"]:
                    in_list.append(obj['Number'])
                np_link_print = settings.NOVA_POSHTA_PRINT_SCAN_SHEET_URL_TEMPLATE.format(
                    ref=register_Ref,
                    api_key=settings.NOVA_POSHTA_API_KEY
                )
                dt_obj = datetime.datetime.strptime(date, '%Y-%m-%d %H:%M:%S')
                date_string = dt_obj.strftime('%d.%m.%Y %H:%M')
                regInfoModel = RegisterNPInfo(barcode_string=register_number, register_url=np_link_print, date=date_string, documentsId=in_list, for_orders=for_orders_name_list)
                regInfoModel.save()

                return redirect(np_link_print)

            if data["errors"]:
                errors = data["errors"]
                print(errors)
                for error in errors:
                    messages.info(request, error)
                return render(request, 'supplies/orders/orders_new.html',
                              {'title': title, 
                               'orders': orders, 
                               'orderFilter': orderFilter,
                               'order_tabs': order_tabs,
                               'isOrders': True,
                               'totalCount': totalCount,
                               'isOrdersTab': True,
                               'disable_order_confirmation_send_action': disable_order_confirmation_send_action,
                               'is_more_then_one_order_exists_for_the_same_place': is_more_then_one_order_exists_for_the_same_place,
                               'uncomplete_orders_exists': uncomplete_orders_exists})


    return render(request, 'supplies/orders/orders_new.html',
                  {'title': title, 
                   'orders': orders, 
                   'orderFilter': orderFilter,
                   'order_tabs': order_tabs,
                   'isOrders': True, 
                   'totalCount': totalCount,
                   'isOrdersTab': True, 
                   'disable_order_confirmation_send_action': disable_order_confirmation_send_action,
                   'pinned_orders_exists': pinned_orders_exists, 
                   'is_more_then_one_order_exists_for_the_same_place': is_more_then_one_order_exists_for_the_same_place,
                   'uncomplete_orders_exists': uncomplete_orders_exists})


def _save_collection_view_prefs(request, mode_field):
    """Зберігає вибір вигляду/групування у AppSettings. Повертає оновлені налаштування."""
    app_settings = request.user.get_app_settings()
    changed = []

    view_mode = request.POST.get('view_mode')
    if view_mode in ORDERS_VIEW_MODE_VALUES and getattr(app_settings, mode_field) != view_mode:
        setattr(app_settings, mode_field, view_mode)
        changed.append(mode_field)

    group_by = request.POST.get('group_by_status')
    if group_by is not None:
        group_by_bool = group_by in ('1', 'true', 'True', 'on')
        if app_settings.orders_group_by_status != group_by_bool:
            app_settings.orders_group_by_status = group_by_bool
            changed.append('orders_group_by_status')

    if changed:
        app_settings.save(update_fields=changed)
    return app_settings


@login_required(login_url='login')
@require_POST
def orders_list_refresh(request):
    """Перемикач вигляду списку замовлень: зберігає вибір і віддає список наново."""
    app_settings = _save_collection_view_prefs(request, 'orders_view_mode')
    ordersObj, _ = _orders_base_queryset(request.user)
    base_url = reverse('orders')
    client_id = request.POST.get('client_id')
    if client_id and client_id.isdigit():
        # Сторінка замовлень однієї організації: не підмішуємо решту.
        ordersObj = ordersObj.filter(place_id=client_id).order_by('-id')
        base_url = reverse('ordersForClient', args=[client_id])
    order_filtered = OrderFilter(request.POST, queryset=ordersObj).qs
    orders_page = _orders_page_from_filtered(
        order_filtered,
        page_number=request.POST.get('page'),
        skip_pagination=_orders_skip_pagination(request.POST),
    )
    list_url = _orders_list_url(base_url, request.POST, getattr(orders_page, 'number', 1))
    response = render(request, 'partials/orders/orders_panel.html', {
        'orders': orders_page,
        'orders_next_url': list_url,
        'disable_order_confirmation_send_action': app_settings.disable_order_confirmation_send_action,
    })
    # Фільтри тримаємо в адресі: оновлення сторінки й повернення з деталей їх не губить.
    response['HX-Replace-Url'] = list_url
    return response


@login_required(login_url='login')
@require_POST
def preorders_list_refresh(request):
    """Те саме для передзамовлень: фільтри, вкладки, архів, сторінки й вигляд."""
    _save_collection_view_prefs(request, 'preorders_view_mode')
    is_archive = request.POST.get('archive_mode') == '1'
    all_preorders, _ = _preorders_analytics_base_queryset(request.user)
    orders = _preorders_list_queryset(request.user, is_archive=is_archive)
    base_url = reverse('preorders')
    client_id = request.POST.get('client_id')
    if client_id and client_id.isdigit():
        # Сторінка однієї організації: не підмішуємо решту.
        all_preorders = all_preorders.filter(place_id=client_id)
        orders = orders.filter(place_id=client_id)
        base_url = reverse('agreementsForClient', args=[client_id])
    page = _preorders_page(PreorderFilter(request.POST, queryset=orders).qs, request.POST, request.POST.get('page'))
    list_url = _preorders_list_url(base_url, request.POST, page.number)
    response = render(request, 'partials/preorders/preorders_panel.html', {
        'orders': page,
        'orders_next_url': list_url,
        'isArchiveChoosed': is_archive,
    })
    response['HX-Replace-Url'] = list_url
    # Після видалення чи зміни статусу лічильники вкладок теж мають бути свіжі.
    trigger_client_event(response, 'preordersCounts', {'counts': [tab['count'] for tab in _preorders_tabs(all_preorders)]})
    return response


@login_required(login_url='login')
def orders_analytics(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'method not allowed'}, status=405)
    ordersObj, is_client = _orders_base_queryset(request.user)
    orderFilter = OrderFilter(request.POST, queryset=ordersObj)
    return JsonResponse(
        build_orders_analytics(
            orderFilter.qs, include_top_places=not is_client, for_user=request.user
        )
    )





def _preorders_list_select_related(qs):
    """Картки списку звертаються до userCreated, place та place.city_ref — без цього сотні N+1."""
    return qs.select_related('userCreated', 'place', 'place__city_ref').prefetch_related('userCreated__groups')


def _preorder_state_priority_qs(qs):
    return qs.annotate(
        state_priority=Case(
            When(state_of_delivery='awaiting_from_customer', then=Value(1)),
            When(state_of_delivery='accepted_by_customer', then=Value(2)),
            When(state_of_delivery='Awaiting', then=Value(3)),
            When(state_of_delivery='Partial', then=Value(4)),
            When(state_of_delivery='Complete', then=Value(5)),
            When(state_of_delivery='Complete_Handle', then=Value(6)),
            default=Value(0),
            output_field=IntegerField(),
        )
    )


def _preorders_analytics_base_queryset(user):
    is_client = user.groups.filter(name='client').exists()
    if is_client:
        return PreOrder.objects.filter(place__user=user), is_client
    return PreOrder.objects.all(), is_client


def _preorders_list_queryset(user, *, is_archive):
    is_client = user.groups.filter(name='client').exists()
    if is_client:
        qs = PreOrder.objects.filter(place__user=user)
    else:
        qs = PreOrder.objects.all()
    qs = qs.filter(isClosed=is_archive)
    qs = _preorder_state_priority_qs(qs)
    return qs.order_by('-isPinned', 'isComplete', 'state_priority', '-id')


PREORDERS_PER_PAGE = 20
# передзамовлення в роботі показуємо всі одразу, без сторінок
PREORDERS_UNPAGED_STATES = {'awaiting_from_customer', 'accepted_by_customer', 'Awaiting'}


def _preorders_page(queryset, data, page_number):
    """Сторінка списку передзамовлень; select_related лише для тих, що рендеряться."""
    states = set(data.getlist('state_of_delivery'))
    unpaged = states and states <= PREORDERS_UNPAGED_STATES and data.get('archive_mode') != '1'
    paginator = Paginator(queryset, max(queryset.count(), 1) if unpaged else PREORDERS_PER_PAGE)
    page = paginator.get_page(page_number)
    page_ids = [p.pk for p in page.object_list]
    if page_ids:
        by_id = {
            p.pk: p
            for p in _preorders_list_select_related(PreOrder.objects.filter(pk__in=page_ids))
        }
        page.object_list = [by_id[pk] for pk in page_ids if pk in by_id]
    return page


def _auto_close_completed_preorders(qs, *, staff_scope=False):
    if staff_scope:
        done_q = Q(state_of_delivery='Complete') | Q(state_of_delivery='Complete_Handle')
        qs.filter(done_q).update(isClosed=True, isComplete=True, isPinned=False)
    else:
        qs.filter(state_of_delivery='Complete').update(isClosed=True, isComplete=True)


PREORDERS_FILTER_FIELDS = (
    'state_of_delivery',
    'for_state_of_client',
    'isPreorder',
    'search_text',
    'date_range_min',
    'date_range_max',
    'archive_mode',
)

PREORDERS_BULK_ACTIONS = (
    'print_choosed',
    'print_choosed_and_status_updated',
    'mark_as_delivery_completed',
    'set_is_closed',
)


def _preorders_list_url(base_url, data, page_number=1):
    """Адреса списку з поточними фільтрами: для рядка браузера і для ?next=."""
    params = [(key, value) for key in PREORDERS_FILTER_FIELDS for value in data.getlist(key) if value]
    if page_number > 1:
        params.append(('page', page_number))
    return f'{base_url}?{urlencode(params)}' if params else base_url


def _preorders_tabs(qs):
    """Вкладки станів із лічильниками (без урахування пошуку та інших фільтрів)."""
    counts = {
        (row['isClosed'], row['state_of_delivery']): row['c']
        for row in qs.order_by().values('isClosed', 'state_of_delivery').annotate(c=Count('pk', distinct=True))
    }
    tabs = [{
        'label': 'Всі', 'state': '', 'archive': '',
        'count': sum(count for (closed, _state), count in counts.items() if not closed),
    }]
    for state, label in (
        ('awaiting_from_customer', 'Формуються'),
        ('accepted_by_customer', 'Підтверджені'),
        ('Awaiting', 'Замовлено у виробника'),
        ('Partial', 'Частково поставлено'),
    ):
        tabs.append({'label': label, 'state': state, 'archive': '', 'count': counts.get((False, state), 0)})
    tabs.append({
        'label': 'Архів', 'state': '', 'archive': '1',
        'count': sum(count for (closed, _state), count in counts.items() if closed),
    })
    return tabs


def _preorders_bulk_allowed(user):
    return user.is_staff or user.groups.filter(name='admin').exists()


def _preorders_response(request, *, base_url, place=None):
    """Спільна сторінка: усі передзамовлення або передзамовлення однієї організації."""
    action = next((name for name in PREORDERS_BULK_ACTIONS if name in request.POST), None)
    if action:
        if not _preorders_bulk_allowed(request.user):
            return HttpResponseForbidden("You don't have permission to perform this action")
        selected = request.POST.getlist('xls_preorder_print_buttons')
        if action == 'print_choosed':
            return generate_list_of_xls_from_preorders_list(selected)
        if action == 'print_choosed_and_status_updated':
            return generate_list_of_xls_from_preorders_list(selected, True)
        if action == 'mark_as_delivery_completed':
            generate_list_of_xls_from_preorders_list(selected, False, True)
        else:
            generate_list_of_xls_from_preorders_list(selected, False, False, True)
        return redirect(_preorders_list_url(base_url, request.POST))

    data = request.POST or request.GET
    is_client = request.user.groups.filter(name='client').exists()
    is_archive = data.get('archive_mode') == '1'
    all_preorders, _ = _preorders_analytics_base_queryset(request.user)
    orders = _preorders_list_queryset(request.user, is_archive=is_archive)
    if place:
        all_preorders = all_preorders.filter(place=place)
        orders = orders.filter(place=place)
    elif not is_archive:
        _auto_close_completed_preorders(orders, staff_scope=not is_client)

    preorder_filter = PreorderFilter(data, queryset=orders)
    context = {
        'title': 'Передзамовлення',
        'isArchiveChoosed': is_archive,
        'orders': _preorders_page(preorder_filter.qs, data, request.GET.get('page')),
        'preorderFilter': preorder_filter,
        'preorder_tabs': _preorders_tabs(all_preorders),
        'preorders_bulk_allowed': _preorders_bulk_allowed(request.user),
        'selected_states': data.getlist('state_of_delivery'),
        'date_from': data.get('date_range_min', ''),
        'date_to': data.get('date_range_max', ''),
        'isPreordersTab': True,
    }
    if place:
        context.update({'fromClientList': True, 'client_id': place.pk, 'client_place': place})
    return render(request, 'supplies/orders/preorders.html', context)


@login_required(login_url='login')
def preorders(request):
    return _preorders_response(request, base_url=reverse('preorders'))


@login_required(login_url='login')
def preorders_analytics(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'method not allowed'}, status=405)
    base, is_client = _preorders_analytics_base_queryset(request.user)
    preorderFilter = PreorderFilter(request.POST, queryset=base)
    return JsonResponse(
        build_preorders_analytics(
            preorderFilter.qs, include_top_places=not is_client, for_user=request.user
        )
    )


@login_required(login_url='login')
@require_http_methods(['DELETE', 'POST'])
def deletePreorder(request, order_id):
    # Ті самі умови, за яких на картці є кнопка видалення.
    available, _ = _preorders_analytics_base_queryset(request.user)
    preorder = get_object_or_404(
        available, pk=order_id, isClosed=False,
        state_of_delivery__in=('awaiting_from_customer', 'accepted_by_customer'),
    )
    preorder.delete()
    response = HttpResponse(status=200)
    trigger_client_event(response, 'preordersChanged', {})  # список оновиться з тими самими фільтрами
    return response


@login_required(login_url='login')
@client_sees_only_own(PreOrder, 'order_id')
def updatePreorderStatus(request, order_id):
    order = _preorders_list_select_related(PreOrder.objects.filter(pk=order_id)).get()

    order.isComplete = True
    order.state_of_delivery = 'accepted_by_customer'
    order.dateSent = timezone.now().date()
    order.save()

    return render(request, 'partials/preorders/preorder_preview_cell.html', {'order': order})

@login_required(login_url='login')
def updatePreorderStatusPinned(request, order_id):
    if not (request.user.groups.filter(name='empl').exists() or request.user.is_staff):
        return HttpResponseForbidden("You don't have permission to perform this action")
        
    order = _preorders_list_select_related(PreOrder.objects.filter(pk=order_id)).get()
    is_pinned = request.POST.get('is_pinned')
    is_pinned_bool = is_pinned.lower() == 'true'
    order.isPinned = is_pinned_bool
    order.save(update_fields=['isPinned'])
    
    return render(request, 'partials/preorders/preorder_preview_cell.html', {'order': order})

def updateOrderPinnedStatus(request, order_id):
    if not (request.user.groups.filter(name='empl').exists() or request.user.is_staff):
        return HttpResponseForbidden("You don't have permission to perform this action")
        
    is_pinned = request.POST.get('is_pinned')
    is_pinned_bool = is_pinned.lower() == 'true'
    
    order = _order_singleton_for_card(order_id)
    if order is None:
        return HttpResponseForbidden('Order not found')
    order.isPinned = is_pinned_bool
    order.save(update_fields=['isPinned'])
    # Check if user agent is mobile
    return render(request, 'partials/orders/order_preview_cel.html', {'order': order})

def update_order_status_core(order_id_or_obj, user):
    # Check if the first parameter is an Order object or an ID
    
    preorder_from_supply = None
    if isinstance(order_id_or_obj, Order):
        order = order_id_or_obj
    else:
        order = Order.objects.get(id=order_id_or_obj)
    
    if order.isComplete:
        raise ValueError('Це замовлення вже завершено і не може бути оновлено')
    
    try:
        with transaction.atomic():
            supps = order.supplyinorder_set.all()
            for el in supps:
                countInOrder = el.count_in_order
                
                if el.supply:
                    supp = el.supply
                    
                    # Fix None values
                    if supp.countOnHold is None:
                        supp.countOnHold = 0
                    if supp.count is None:
                        supp.count = 0
                    
                    new_count_on_hold = max(0, supp.countOnHold - countInOrder)
                    new_count = max(0, supp.count - countInOrder)
                    
                    supp.countOnHold = new_count_on_hold
                    supp.count = new_count
                    if new_count == 0:
                        supp.delete()
                    else:
                        supp.save(update_fields=['countOnHold', 'count'])

                try:
                    if el.supply_in_booked_order:
                        supply_in_booked_order = el.supply_in_booked_order
                        
                        # Fix None values
                        if supply_in_booked_order.countOnHold is None:
                            supply_in_booked_order.countOnHold = 0
                        if supply_in_booked_order.count_in_order is None:
                            supply_in_booked_order.count_in_order = 0
                        
                        new_count_on_hold = max(
                            0, supply_in_booked_order.countOnHold - countInOrder)
                        new_count_in_order = max(
                            0, supply_in_booked_order.count_in_order - countInOrder)
                        
                        supply_in_booked_order.countOnHold = new_count_on_hold
                        supply_in_booked_order.count_in_order = new_count_in_order

                        if supply_in_booked_order.count_in_order == 0:
                            supply_in_booked_order.delete()
                        else:
                            supply_in_booked_order.save(
                                update_fields=['countOnHold', 'count_in_order'])
                except SupplyInBookedOrder.DoesNotExist:
                    # Партію вибрано повністю: разом із нею видалилося й бронювання.
                    # Поставку в передзамовленні нижче все одно треба зарахувати.
                    pass

                try:
                    if el.supply_in_preorder:
                        genSupInPreorder = el.supply_in_preorder
                        
                        # Fix None values
                        if genSupInPreorder.count_in_order is None:
                            genSupInPreorder.count_in_order = 0
                        if genSupInPreorder.count_in_order_current is None:
                            genSupInPreorder.count_in_order_current = 0
                        
                        genSupInPreorder.count_in_order_current += el.count_in_order
                        
                        if genSupInPreorder.count_in_order - genSupInPreorder.count_in_order_current <= 0:
                           genSupInPreorder.state_of_delivery = 'Complete'
                        else:
                            genSupInPreorder.state_of_delivery = 'Partial'
                        
                        genSupInPreorder.save()
                        
                        if order.for_preorder is None and genSupInPreorder.supply_for_order is not None:
                            if preorder_from_supply != genSupInPreorder.supply_for_order:
                                preorder_from_supply = genSupInPreorder.supply_for_order
                                preorder_from_supply.update_order_state_of_delivery_status()
                except SupplyInPreorder.DoesNotExist:
                    # If the preorder doesn't exist, just continue with the next item
                    continue

            if order.for_preorder:
                preorder = order.for_preorder
                preorder.update_order_state_of_delivery_status()
            if order.related_preorders:
                print("upd order status for related preorders: ", order.related_preorders.all().count())
                for preorder in order.related_preorders.all():
                    preorder.update_order_state_of_delivery_status()
                    
            order.isComplete = True
            order.dateToSend = None
            order.dateSent = timezone.now().date()
            order.userSent = user
            order.save()        

        return order
    except Exception as e:
        # Re-raise the exception to be handled by the calling function
        raise ValueError(f'Помилка при оновленні статусу замовлення: {str(e)}')


@login_required(login_url='login')
@client_sees_only_own(Order, 'order_id')
def orderUpdateStatus(request, order_id):
    try:
        order = Order.objects.get(id=order_id)
        
        if order.isComplete:
            raise ValueError('Це замовлення вже завершено і не може бути закрито.\nОновіть сторінку браузера.')
            
        update_order_status_core(order_id, request.user)
        order = _order_singleton_for_card(order_id)
        if order is None:
            raise ValueError('Замовлення не знайдено після оновлення')
        
        return render(request, 'partials/orders/order_preview_cel.html', {'order': order})
    except Exception as e:
        # Return error response with status code 400
        return JsonResponse({
            'error': True,
            'message': f'№{order_id}: ' + str(e)
        }, status=400)


@login_required(login_url='login')
@client_sees_only_own(Place, 'client_id')
def ordersForClient(request, client_id):
    place = get_object_or_404(Place, pk=client_id)
    orders = place.order_set.all().order_by('-id')
    filter_data = _orders_filter_data(request)
    orderFilter = OrderFilter(filter_data, queryset=orders)
    order_filtered = orderFilter.qs
    orders_page = _orders_page_from_filtered(
        order_filtered,
        page_number=request.GET.get('page'),
        skip_pagination=_orders_skip_pagination(filter_data),
    )
    title = f'Всі замовлення для клієнта: \n {place.name}, {place.city_ref.name}'
    if not orders.exists():
        title = f'В клієнта "{place.name}, {place.city_ref.name}" ще немає замовлень'

    return render(request, 'supplies/orders/orders_new.html', {
        'title': title,
        'orders': orders_page,
        'orderFilter': orderFilter,
        'order_tabs': _orders_tabs(orders, filter_data, with_deadlines=not request.user.isClient()),
        'client_place': place,
        'isClients': True,
        'client_id': client_id,
    })


@login_required(login_url='login')
@client_sees_only_own(Place, 'client_id')
def orders_for_client_analytics(request, client_id):
    place = get_object_or_404(Place, pk=client_id)
    orders = place.order_set.all().order_by('-id')
    orderFilter = OrderFilter(request.GET, queryset=orders)
    return JsonResponse(
        build_orders_analytics(
            orderFilter.qs, include_top_places=False, for_user=request.user
        )
    )


@login_required(login_url='login')
@client_sees_only_own(Place, 'client_id')
def agreementsForClient(request, client_id):
    place = get_object_or_404(Place.objects.select_related('city_ref'), pk=client_id)
    return _preorders_response(request, base_url=reverse('agreementsForClient', args=[client_id]), place=place)


@login_required(login_url='login')
@client_sees_only_own(Place, 'client_id')
def agreements_for_client_analytics(request, client_id):
    place = get_object_or_404(Place, pk=client_id)
    preorderFilter = PreorderFilter(request.GET, queryset=place.preorder_set.all())
    return JsonResponse(
        build_preorders_analytics(
            preorderFilter.qs, include_top_places=False, for_user=request.user
        )
    )


@login_required(login_url='login')
@client_sees_only_own(Place, 'client_id')
def devicesForClient(request, client_id):
    place = get_object_or_404(Place.objects.select_related('city_ref'), pk=client_id)
    return render(request, 'supplies/devices/devices.html', {
        'title': 'Прилади',
        'place': place,
        'devices': devices_list_queryset(place.device_set.order_by('-id')),
    })


@login_required(login_url='login')
def devicesList(request):
    device_filter = DeviceFilter(request.GET, queryset=visible_to(request.user, Device.objects.order_by('-id')))
    return render(request, 'supplies/devices/devices.html', {
        'title': 'Прилади',
        'devices': devices_list_queryset(device_filter.qs),
        'filter': device_filter,
        'filter_query': request.GET.urlencode(),
        'is_filtered': any(request.GET.get(name) for name in ('q', 'in_city', 'in_place', 'general_device')),
    })


@login_required(login_url='login')
@client_sees_only_own(Place, 'client_id')
def serviceNotesForClient(request, client_id):
    place = get_object_or_404(Place.objects.select_related('city_ref'), pk=client_id)
    return render(request, 'supplies/service/serviceNotes.html', {
        'title': 'Сервісні записи',
        'place': place,
        'notes': Paginator(
            servicenotes_list_queryset(place.servicenote_set.order_by('-id')), 30).get_page(request.GET.get('page')),
    })


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'engineer'])
@translation.override('uk')
def createNote(request):
    form = ServiceNoteForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        form.instance.from_user = request.user
        form.save()
        return redirect('/serviceNotes')
    return _form_page(request, 'Новий сервісний запис', form, '/serviceNotes')


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'engineer'])
@translation.override('uk')
def createNote_for_client(request, client_id):
    client = get_object_or_404(Place.objects.select_related('city_ref'), pk=client_id)
    is_modal = 'modal' in request.GET
    form = ServiceNoteForm(request.POST if request.method == 'POST' else None)
    form.fields.pop('for_place')  # клієнт відомий з адреси
    if request.method == 'POST' and form.is_valid():
        form.instance.from_user = request.user
        form.instance.for_place = client
        form.save()
        if is_modal:
            return _client_card_response(request, client)
        return redirect('/serviceNotes')
    if is_modal:
        return _modal_form(request, form, 'Додати сервісну замітку', str(client))
    return _form_page(request, 'Новий сервісний запис', form, '/serviceNotes', place=client)


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'engineer'])
@translation.override('uk')
def updateNote(request, note_id):
    """Редагує лише автор: його імʼя лишається під записом."""
    note = get_object_or_404(ServiceNote, pk=note_id)
    if note.from_user_id != request.user.id:
        raise PermissionDenied
    form = ServiceNoteForm(request.POST or None, instance=note)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return redirect('/serviceNotes')
    return _form_page(request, f'Сервісний запис №{note_id}', form, '/serviceNotes')


def _form_page(request, title, form, back_url, place=None):
    return render(request, 'supplies/base/form_page.html', {
        'title': title, 'form': form, 'back_url': back_url, 'place': place})


def _modal_form(request, form, title, subtitle, **extra):
    """Вікно з формою (static/js/modal.js). Форма з помилками повертається в те саме вікно."""
    return render(request, 'partials/modals/form.html', {
        'form': form, 'modal_title': title, 'subtitle': subtitle, **extra})


def _supply_row_response(request, general_supply):
    """Свіжий рядок товару на складі після збереження у вікні."""
    mobile = get_user_agent(request).is_mobile
    html = render_to_string(f"partials/supplies/supply_row{'_mobile' if mobile else ''}.html", {
        'el': GeneralSupply.objects.get(pk=general_supply.pk), 'request': request})
    return JsonResponse({'html': html, 'generalSuppId': general_supply.pk, 'success': True})


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
@translation.override('uk')
def updateSupply(request, supp_id):
    lot = get_object_or_404(Supply.objects.select_related('general_supply'), id=supp_id)
    general_supply = lot.general_supply
    title = f'LOT {lot.supplyLot}' if lot.supplyLot else 'LOT без номера'
    if request.method == 'POST' and 'delete' in request.POST:
        lot.delete()
        return _supply_row_response(request, general_supply)
    form = SupplyForm(request.POST if request.method == 'POST' else None, instance=lot)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return _supply_row_response(request, general_supply)

    booked = lot.supplyinbookedorder_set.aggregate(total=Sum('count_in_order'))['total']
    return _modal_form(
        request, form, 'Редагувати LOT', general_supply.name,
        delete_confirm=f'Видалити {title} зі складу?' + (
            f' Разом із ним зникне бронювання: {booked} шт.' if booked else ''))


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
def addSupplyToExistOrder(request, supp_id):
    supp = Supply.objects.get(id=supp_id)
    orderForm = OrderForm(request.POST or None)
    supply = SupplyInOrderInCart(count_in_order=1, supply=supp, lot=supp.supplyLot, date_expired=supp.expiredDate)
    if request.method == 'POST':

        count = int(request.POST.get('count_list'))
        if orderForm.is_valid():
            order = orderForm.cleaned_data['order']

            try:
                suppInOrder = SupplyInOrder.objects.get(supply=supp, generalSupply=supp.general_supply,
                                                        supply_for_order=order, lot=supp.supplyLot,
                                                        date_created=supp.dateCreated, date_expired=supp.expiredDate)
                suppInOrder.count_in_order += count
            except:
                suppInOrder = SupplyInOrder(count_in_order=count, supply=supp,
                                            generalSupply=supp.general_supply, supply_for_order=order,
                                            lot=supp.supplyLot,
                                            date_created=supp.dateCreated, date_expired=supp.expiredDate,
                                            internalName=supp.general_supply.name,
                                            internalRef=supp.general_supply.ref)
            suppInOrder.save()
            supp.countOnHold += count
            supp.save(update_fields=['countOnHold'])
            next = request.POST.get('next')
            return HttpResponseRedirect(next)

    return render(request, 'supplies/supplies/create_new_lot_modal.html',
                  {'form': orderForm, 'supplies': [supply], 'placeExist': True})


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl', 'client'])
def addSupplyToExistPreOrder(request, supp_id):
    supp = Supply.objects.get(id=supp_id)
    orderForm = PreOrderForm(request.POST or None)
    supply = SupplyInOrderInCart(count_in_order=1, supply=supp, lot=supp.supplyLot, date_expired=supp.expiredDate)
    isClient = request.user.groups.filter(name='client').exists()
    if isClient:
        orderForm.fields['order'].queryset = PreOrder.objects.filter(isComplete=False, place__user=request.user)

    if request.method == 'POST':

        count = int(request.POST.get('count_list'))
        if orderForm.is_valid():
            order = orderForm.cleaned_data['order']

            try:
                suppInOrder = SupplyInPreorder.objects.get(supply=supp, generalSupply=supp.general_supply,
                                                           supply_for_order=order, lot=supp.supplyLot,
                                                           date_created=supp.dateCreated, date_expired=supp.expiredDate)
                suppInOrder.count_in_order += count
            except:
                suppInOrder = SupplyInPreorder(count_in_order=count, supply=supp,
                                               generalSupply=supp.general_supply, supply_for_order=order,
                                               lot=supp.supplyLot,
                                               date_created=supp.dateCreated, date_expired=supp.expiredDate)
            suppInOrder.save()
            next = request.POST.get('next')
            return HttpResponseRedirect(next)

    return render(request, 'supplies/supplies/create_new_lot_modal.html',
                  {'form': orderForm, 'supplies': [supply], 'placeExist': True})


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl', 'client'])
def addSupplyToExistPreOrderGeneral(request, supp_id):
    general_supp = GeneralSupply.objects.get(id=supp_id)
    orderForm = PreOrderForm(request.POST or None)
    supply = SupplyInPreorderInCart(count_in_order=1, supply_for_order=None, general_supply=general_supp)
    isClient = request.user.groups.filter(name='client').exists()
    if isClient:
        orderForm.fields['order'].queryset = PreOrder.objects.filter(isComplete=False, place__user=request.user)

    if request.method == 'POST':

        count = int(request.POST.get('count_list'))
        if orderForm.is_valid():
            order = orderForm.cleaned_data['order']

            try:
                suppInOrder = SupplyInPreorder.objects.get(generalSupply=general_supp, supply_for_order=order,
                                                           date_expired=None)
                suppInOrder.count_in_order += count
            except:
                suppInOrder = SupplyInPreorder(generalSupply=general_supp, supply_for_order=order, date_expired=None,
                                               count_in_order=count)

            suppInOrder.save()
            next = request.POST.get('next')
            return redirect(f"/preorders/{order.id}")

    return render(request, 'supplies/supplies/create_new_lot_modal.html',
                  {'form': orderForm, 'supplies': [supply]})


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
@translation.override('uk')
def updateGeneralSupply(request, supp_id):
    supply = get_object_or_404(GeneralSupply, id=supp_id)
    name = supply.name
    if request.method == 'POST' and 'delete' in request.POST:
        supply.delete()
        return JsonResponse({'success': True})
    form = NewGeneralSupplyForm(
        request.POST if request.method == 'POST' else None, request.FILES or None, instance=supply)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return _supply_row_response(request, supply)

    lost = [f'{label}: {count}' for label, count in (
        ('LOT на складі', supply.general.count()),
        ('бронювання', supply.supplyinbookedorder_set.count()),
        ('рядки в поставках', supply.deliverysupplyincart_set.count())) if count]
    return _modal_form(
        request, form, 'Редагувати товар', name,
        delete_confirm=f'Видалити товар «{name}»?' + (f' Разом із ним зникнуть: {", ".join(lost)}.' if lost else ''))


def _referer_path(request, default='/'):
    """Сторінка, з якої відкрили вікно: саме на неї, а не на вміст вікна, веде кнопка «назад»."""
    came_from = urlparse(request.META.get('HTTP_REFERER') or '')
    if came_from.netloc != request.get_host():
        return default
    return came_from.path + (f'?{came_from.query}' if came_from.query else '')


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
def history_for_supply(request, supp_id):
    generalSupp = get_object_or_404(GeneralSupply.objects.select_related('category'), id=supp_id)
    # supplies = generalSupp.supplyforhistory_set.all().order_by('-id')
    in_orders = (
        generalSupp.inGeneralSupp.all()
        .order_by('-id')
        .select_related('supply_for_order__place__city_ref')
    )
    total_count_in_orders = in_orders.aggregate(total_count=Sum('count_in_order'))['total_count']

    in_preorders = (
        generalSupp.supplyinpreorder_set.all()
        .order_by('-id')
        .select_related('supply_for_order__place__city_ref')
    )
    total_count_in_preorders = in_preorders.aggregate(total_count=Sum('count_in_order'))['total_count']

    in_deliveries = (
        generalSupp.deliverysupplyincart_set.all()
        .order_by('-id')
        .select_related('delivery_order')
    )
    total_count_in_deliveries = in_deliveries.aggregate(total_count=Sum('count'))['total_count']

    in_booked_sup = (
        generalSupp.supplyinbookedorder_set.all()
        .order_by('-id')
        .select_related('supply_for_place__city_ref', 'supply')
    )
    total_count_in_booked_sup = in_booked_sup.aggregate(total_count=Sum('count_in_order'))['total_count']

    return render(request, 'supplies/supplies/history_for_supply_list.html',
                  {'generalSupp': generalSupp, 'back_url': _referer_path(request),
                   'supplies': in_orders,
                   'in_preorders': in_preorders,
                   'in_deliveries': in_deliveries,
                   'in_booked_sup': in_booked_sup,
                   'total_count_in_orders': total_count_in_orders,
                   'total_count_in_booked_sup': total_count_in_booked_sup,
                   'total_count_in_preorders': total_count_in_preorders,
                   'total_count_in_deliveries': total_count_in_deliveries})



@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
@translation.override('uk')
def addNewLotforSupply(request, supp_id):
    general_supply = get_object_or_404(GeneralSupply, id=supp_id)
    form = SupplyForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        lot = form.save(commit=False)
        with transaction.atomic():
            # такий самий LOT із тим самим терміном не дублюється — додається кількість
            same = general_supply.general.select_for_update().filter(
                supplyLot=lot.supplyLot, expiredDate=lot.expiredDate).first()
            if same:
                same.count = (same.count or 0) + lot.count
                same.save()
            else:
                lot.general_supply = general_supply
                lot.category = general_supply.category
                lot.name = general_supply.name
                lot.ref = general_supply.ref
                lot.save()
        return _supply_row_response(request, general_supply)
    return _modal_form(request, form, 'Додати LOT', general_supply.name)


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
def addgeneralSupply(request):
    form = NewSupplyForm()
    if request.method == 'POST':
        form = NewSupplyForm(request.POST)
        if form.is_valid():
            try:
                genSupp = GeneralSupply.objects.get(name=form.cleaned_data['name'].strip())
            except:
                genSupp = GeneralSupply(name=form.cleaned_data['name'].strip(), ref=form.cleaned_data['ref'].strip(),
                                        category=form.cleaned_data['category'])
            genSupp.save()
            obj = form.save(commit=False)
            obj.general_supply = genSupp
            obj.save()
            # form.save()
            return redirect('/')

    return _form_page(request, 'Новий товар', form, '/')


# ---------- довідники: міста й категорії ----------

def _city_rows(**filters):
    """Міста з кількістю записів, які зникнуть разом із містом."""
    cities = City.objects.filter(**filters).annotate(
        places=related_count_subquery(Place, 'city_ref'),
        devices=related_count_subquery(Device, 'in_city'),
        orders=related_count_subquery(Order, 'place__city_ref'),
        preorders=related_count_subquery(PreOrder, 'place__city_ref'),
    ).order_by('name')
    for city in cities:
        city.counts = [
            ('Клієнти', city.places, f'/clientsInfo?city_ref={city.id}'),
            ('Прилади', city.devices, f'/allDevices/?in_city={city.id}'),
            ('Замовлення', city.orders, ''), ('Передзамовлення', city.preorders, '')]
    return sorted(cities, key=lambda row: uk_sort_key(row.name))


def _category_rows(**filters):
    """Категорії з кількістю записів, які зникнуть разом із категорією."""
    categories = Category.objects.filter(**filters).annotate(
        names=related_count_subquery(GeneralSupply, 'category'),
        in_orders=related_count_subquery(SupplyInOrder, 'generalSupply__category'),
        in_preorders=related_count_subquery(SupplyInPreorder, 'generalSupply__category'),
    ).order_by('name')
    lots = defaultdict(int)
    for own, by_name in Supply.objects.values_list('category_id', 'general_supply__category_id'):
        for category_id in {own, by_name}:
            lots[category_id] += 1
    for category in categories:
        category.counts = [
            ('Назви товарів', category.names, f'/?category={category.id}'),
            ('Партії на складі', lots[category.id], ''),
            ('У замовленнях', category.in_orders, ''), ('У передзамовленнях', category.in_preorders, '')]
    return sorted(categories, key=lambda row: uk_sort_key(row.name))


DIRECTORIES = {
    'city': {
        'form': NewCityForm, 'rows': _city_rows, 'title': 'Міста', 'add_title': 'Нове місто', 'page': 'add-new-city',
        'update': 'update-city', 'delete': 'delete-city', 'added': 'Місто «{}» додано',
        'warning': 'Разом із містом назавжди зникають його клієнти з працівниками, замовленнями, '
                   'передзамовленнями, сервісними записами та приладами.',
    },
    'category': {
        'form': NewCategoryForm, 'rows': _category_rows, 'title': 'Категорії товарів', 'add_title': 'Нова категорія',
        'page': 'add-new-supply-category', 'update': 'update-supply-category', 'delete': 'delete-supply-category',
        'added': 'Категорію «{}» додано',
        'warning': 'Разом із категорією назавжди зникають її назви товарів, партії на складі '
                   'та рядки цих товарів у замовленнях і передзамовленнях.',
    },
}


def _directory_page(request, kind):
    directory = DIRECTORIES[kind]
    form = directory['form'](request.POST or None)
    if request.method == 'POST' and form.is_valid():
        messages.success(request, directory['added'].format(form.save().name))
        return redirect(directory['page'])
    return render(request, 'supplies/supplies/directory.html', {
        'title': directory['title'], 'directory': directory, 'form': form, 'rows': directory['rows']()})


def _directory_update(request, kind, pk):
    directory = DIRECTORIES[kind]
    form_class = directory['form']
    item = get_object_or_404(form_class._meta.model, pk=pk)
    form = form_class(request.POST, instance=item)
    context = {'directory': directory}
    if form.is_valid():
        form.save()
        context['saved'] = True
    else:
        context.update(error=form.errors['name'][0], typed=request.POST.get('name', ''))
    return render(request, 'partials/supplies/directory_row.html', {
        **context, 'row': directory['rows'](pk=pk)[0]})


def _directory_delete(request, kind, pk, cascade):
    """Непорожній запис видаляється лише з підтвердженням: поле confirm = його назва."""
    rows = DIRECTORIES[kind]['rows'](pk=pk)
    if not rows:
        raise Http404
    row = rows[0]
    has_records = any(count for _, count, _ in row.counts)
    if has_records and request.POST.get('confirm', '').strip() != (row.name or '').strip():
        return JsonResponse({'error': 'Назва не збігається. Нічого не видалено.'}, status=409)
    cascade(row)
    return JsonResponse({'ok': True})


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
@translation.override('uk')
def addNewCity(request):
    return _directory_page(request, 'city')


@require_POST
@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
@translation.override('uk')
def update_city(request, city_id):
    return _directory_update(request, 'city', city_id)


def _cascade_delete_city(city):
    Place.objects.filter(city_ref=city).delete()
    Device.objects.filter(in_city=city).delete()
    city.delete()


@require_POST
@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
@transaction.atomic
def delete_city(request, city_id):
    return _directory_delete(request, 'city', city_id, _cascade_delete_city)


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
@translation.override('uk')
def addNewCategory(request):
    return _directory_page(request, 'category')


@require_POST
@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
@translation.override('uk')
def update_supply_category(request, category_id):
    return _directory_update(request, 'category', category_id)


def _cascade_delete_category(category):
    general_supplies = GeneralSupply.objects.filter(category=category)
    gs_ids = list(general_supplies.values_list('pk', flat=True))

    if gs_ids:
        SupplyInPreorder.objects.filter(generalSupply_id__in=gs_ids).delete()
        SupplyInOrder.objects.filter(generalSupply_id__in=gs_ids).delete()
        general_supplies.delete()

    Supply.objects.filter(category=category).delete()
    category.delete()


@require_POST
@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
@transaction.atomic
def delete_supply_category(request, category_id):
    return _directory_delete(request, 'category', category_id, _cascade_delete_category)


@team_only
@translation.override('uk')
def addgeneralSupplyOnly(request):
    """Нова назва товару. Якщо REF або SMN уже є, просить підтвердити: з дублем сканер не визначить товар."""
    form = NewGeneralSupplyForm(request.POST or None, request.FILES or None, initial={
        'category': request.GET.get('category')})
    same = []
    if request.method == 'POST' and form.is_valid():
        match = Q()
        for name in ('ref', 'SMN_code'):
            if form.cleaned_data[name]:
                match |= Q(**{f'{name}__iexact': form.cleaned_data[name]})
        if match and 'allow_same' not in request.POST:
            same = list(GeneralSupply.objects.select_related('category').filter(match).order_by('id')[:10])
        if not same:
            supply = form.save()
            messages.success(request, f'Товар «{supply.name}» додано')
            return redirect(f"{reverse('add-general-supply')}?category={supply.category_id}")

    return render(request, 'supplies/supplies/add_general_supply.html', {
        'title': 'Нова назва товару', 'form': form, 'same': same})


ADD_CLIENT_TEMPLATE = 'supplies/clients/add_client.html'


def _render_add_client_page(request, form):
    return render(request, ADD_CLIENT_TEMPLATE, {
        'title': 'Новий клієнт',
        'form': form})


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
@translation.override('uk')
def addNewClient(request):
    form = CreateClientForm(request.POST or None)

    if request.method == 'POST' and form.is_valid():
        name = form.cleaned_data['name']
        city_ref = form.cleaned_data['city_ref']
        address = form.cleaned_data['address']
        link = form.cleaned_data['link']
        organization_code = form.cleaned_data['organization_code']
        isPrivatePlace = form.cleaned_data['isPrivatePlace']

        org = Place(name=name, city_ref=city_ref, address=address, link=link, isPrivatePlace=isPrivatePlace,
                    isDocumentsRequired=form.cleaned_data['isDocumentsRequired'])

        if organization_code:
            params = {
                "apiKey": "99f738524ca3320ece4b43b10f4181b1",
                "modelName": "Counterparty",
                "calledMethod": "save",
                "methodProperties": {
                    "CounterpartyType": "Organization",
                    "EDRPOU": f'{organization_code}',
                    "CounterpartyProperty": "Recipient"
                }
            }
            org.organization_code = organization_code
            try:
                data = requests.get(
                    'https://api.novaposhta.ua/v2.0/json/', data=json.dumps(params), timeout=15).json()
            except (requests.RequestException, ValueError):
                form.add_error('organization_code', 'Нова Пошта не відповідає. Спробуйте ще раз або '
                                                    'збережіть без коду й додайте його пізніше.')
                return _render_add_client_page(request, form)
            if data.get("data"):
                orgData = data["data"][0]
                org.ref_NP = orgData["Ref"]
                org.isAddedToNP = data["success"]
                org.name_in_NP = orgData["Description"]

            if data.get("errors"):
                for error in data["errors"]:
                    form.add_error('organization_code', f'Нова Пошта: {error}')
                return _render_add_client_page(request, form)

        org.save()
        allowed_categories = form.cleaned_data.get('allowed_categories')
        if allowed_categories:
            org.allowed_categories.set(allowed_categories)
        messages.success(request, f'Клієнта «{org.name}» додано')
        return redirect(f"/clientsInfo?{urlencode({'search': org.name})}")

    return _render_add_client_page(request, form)


def _client_card_response(request, place):
    """Свіжа картка клієнта після збереження у вікні на /clientsInfo."""
    html = render_to_string('partials/clients/client_card.html', {
        'client': _place_singleton_for_client_card(place.pk) or place,
        'request': request,
    })
    return JsonResponse({'html': html, 'clientId': place.pk, 'success': True})


@login_required(login_url='login')
@client_sees_only_own(Place, 'client_id')
@translation.override('uk')
def addNewDeviceForClient(request, client_id):
    client = get_object_or_404(Place.objects.select_related('city_ref'), pk=client_id)
    is_modal = 'modal' in request.GET
    form = DeviceForm(request.POST if request.method == 'POST' else None, request.FILES or None)
    if request.method == 'POST':
        if form.is_valid():
            form_to_save = form.save(commit=False)  # gives you the instance without saving it
            form_to_save.in_city = client.city_ref
            form_to_save.in_place = client
            form_to_save.save()
            if is_modal:
                return _client_card_response(request, client)
            return redirect('/clientsInfo')

    if is_modal:
        return _modal_form(request, form, 'Додати прилад', str(client))
    return _form_page(request, 'Новий прилад', form, '/clientsInfo', place=client)


def _worker_modal(request, place, worker=None):
    """Контакт клієнта: новий або наявний; за вибором зберігається і в Новій Пошті."""
    title = f'{worker.secondName or ""} {worker.name}'.strip() if worker else ''
    form = WorkerForm(request.POST if request.method == 'POST' else None, instance=worker)
    target = request.POST.get('flexRadioDefault')
    if request.method == 'POST' and form.is_valid():
        contact = form.save(commit=False)
        contact.for_place = place
        counterparty = {
            'asOrganization': place.ref_NP,
            'asPrivateUser': settings.NOVA_POSHTA_SENDER_DMDX_REF_PRIVATE_COUNTERAGENT,
        }.get(target)
        error = ''
        if counterparty:
            rows, error = np_call('ContactPerson', 'save', {
                'CounterpartyRef': counterparty,
                'FirstName': contact.name, 'LastName': contact.secondName,
                'MiddleName': contact.middleName or '', 'Phone': contact.telNumber,
            })
            if rows and rows[0].get('Ref'):
                contact.ref_NP, contact.ref_counterparty_NP = rows[0]['Ref'], counterparty
            elif not error:
                error = 'Нова Пошта не зберегла контакт. Перевірте імʼя й телефон.'
        if not error:
            # без вибору НП попередній звʼязок контакту з нею лишається
            contact.save()
            return _client_card_response(request, place)
        form.add_error(None, error)

    linked = ''
    if worker and worker.ref_NP and worker.ref_counterparty_NP:
        private = worker.ref_counterparty_NP == settings.NOVA_POSHTA_SENDER_DMDX_REF_PRIVATE_COUNTERAGENT
        linked = 'приватна особа' if private else 'організація'
    return _modal_form(
        request, form, 'Редагувати контакт' if worker else 'Додати контакт', place.name,
        np_choice=True, np_org=place.ref_NP, np_linked=linked, np_target=target,
        delete_confirm=f'Видалити контакт {title}?' if worker else '')


@login_required(login_url='login')
@client_sees_only_own(Workers, 'worker_id')
@translation.override('uk')
def editWorkerInfo(request, worker_id):
    worker = get_object_or_404(Workers.objects.select_related('for_place'), id=worker_id)
    if request.method == 'POST' and 'delete' in request.POST:
        worker.delete()
        return _client_card_response(request, worker.for_place)
    return _worker_modal(request, worker.for_place, worker)


@login_required(login_url='login')
@client_sees_only_own(Workers, 'worker_id')
def worker_card_info_delete_worker(request):
    worker_id = request.POST.get('worker_id')
    worker = Workers.objects.get(id=worker_id)
    worker.delete()
    return HttpResponse(status=200)

@login_required(login_url='login')
@client_sees_only_own(Workers, 'worker_id')
def worker_card_info_edit_action(request):
    worker_id = request.POST.get('worker_id')
    worker = Workers.objects.get(id=worker_id)
    return render(request, 'supplies/clients/editClientDetail_worker_edit_view.html',
                  {'worker': worker})


def _clients_back_url(request):
    """Список клієнтів із тими самими фільтрами й сторінкою, з яких відкрили картку; клієнтові — головна."""
    if request.user.isClient():
        return '/'
    came_from = urlparse(request.POST.get('next') or request.META.get('HTTP_REFERER') or '')
    return '/clientsInfo' + (f'?{came_from.query}' if came_from.path == '/clientsInfo' and came_from.query else '')


def _sync_client_code(client, code):
    """Після зміни ЄДРПОУ: нова організація в НП або відвʼязка від неї. Повертає текст помилки або ''."""
    if not code:
        client.isAddedToNP, client.name_in_NP, client.ref_NP = False, None, None
        return ''
    rows, error = np_call('Counterparty', 'save', {
        'CounterpartyType': 'Organization', 'EDRPOU': code, 'CounterpartyProperty': 'Recipient'})
    if error:
        return error
    if not rows or not rows[0].get('Ref'):
        return 'Нова Пошта не знайшла організацію з таким кодом.'
    client.isAddedToNP, client.name_in_NP, client.ref_NP = True, (rows[0].get('Description') or '')[:200], rows[0]['Ref']
    return ''


@login_required(login_url='login')
@client_sees_only_own(Place, 'client_id')
@translation.override('uk')
def editClientInfo(request, client_id):
    client = get_object_or_404(Place.objects.select_related('city_ref'), id=client_id)
    # is_valid() підставляє нові значення просто в client, тож попередні беремо до неї
    old_title, old_code, old_ref = str(client), (client.organization_code or '').strip() or None, client.ref_NP
    form = ClientForm(request.POST or None, instance=client)
    back_url = _clients_back_url(request)

    if request.method == 'POST' and form.is_valid():
        code = form.cleaned_data['organization_code']
        error = _sync_client_code(client, code) if code != old_code else ''
        if error:
            form.add_error('organization_code', f'{error} Решту змін можна зберегти з попереднім кодом.')
        else:
            form.save()
            messages.success(request, f'Зміни збережено: {client.name}')
            if old_ref and client.ref_NP != old_ref and client.workers.filter(ref_counterparty_NP=old_ref).exists():
                messages.warning(request, 'Контакти цього клієнта лишились у Новій Пошті за попереднім ЄДРПОУ. '
                                          'Додайте отримувача заново, щоб накладна була на нову організацію.')
            return redirect(back_url)

    template = 'supplies/clients/editClientDetail.html'
    if request.GET.get('part') == 'worker':
        template = 'partials/clients/_edit_worker.html'
    return render(request, template, {
        'title': 'Редагування клієнта', 'place_title': old_title, 'old_code': old_code or '',
        'back_url': back_url, 'place': client, 'form': form})


@login_required(login_url='login')
@client_sees_only_own(Place, 'client_id')
@require_POST
def add_client_address(request, client_id):
    """Нова адреса доставки НП: зʼявляється в списку форми редагування, решта її полів лишається як була."""
    client = get_object_or_404(Place, id=client_id)
    # Адреса зберігається в НП за організацією, якщо її туди додано, інакше — за приватною особою
    fields, error = address_from_post(request.POST, client.ref_NP or settings.NOVA_POSHTA_SENDER_DMDX_REF)
    added = None
    if not error:
        same = {key: fields[key] for key in ('address_ref_NP', 'deliveryType')}
        added = client.delivery_places.filter(**same).first() or client.delivery_places.create(**fields)
    form = ClientForm(instance=client, initial={'address_NP': added.pk} if added else None)
    return render(request, 'partials/clients/_new_address.html', {'place': client, 'form': form, 'error': error, 'added': added})


@login_required(login_url='login')
@client_sees_only_own(Place, 'place_id')
@translation.override('uk')
def addNewWorkerForClient(request, place_id):
    return _worker_modal(request, get_object_or_404(Place, id=place_id))


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin'])
def deleteServiceNote(request, note_id):
    note = ServiceNote.objects.get(id=note_id)
    if request.method == 'POST':
        note.delete()
    return redirect('/serviceNotes')


@client_sees_only_own(Order, 'order_id')
def orderDetail_pdf(request, order_id):
    if not getattr(settings, 'ENABLE_WKHTMLTOPDF', True):
        return HttpResponse('PDF (xhtml2pdf) вимкнено (LIGHTWEIGHT_MODE)', status=503)

    order = get_object_or_404(Order, pk=order_id)
    supplies_in_order = order.supplyinorder_set.all()

    response = HttpResponse(content_type='application/pdf')
    response['Content-Disposition'] = 'attachment; filename=orderDetail' + \
                                      str(order.id) + str(order.place.name) + str(order.place.city) + '.pdf'
    template = get_template('supplies/orders/orderdetail-pdf.html')
    pisa_status = render_to_pdf(supplies_in_order)
    return HttpResponse(pisa_status, content_type='application/pdf')


def fetch_resources(uri, rel):
    path = os.path.join(uri.replace(settings.STATIC_URL, ""))
    return path


def render_to_pdf(supplies_in_order):
    template = get_template('supplies/orderdetail-pdf.html')
    html = template.render({'supps': supplies_in_order})
    result = BytesIO()
    pdf = pisa.pisaDocument(BytesIO(html.encode('utf-8')), result, link_callback=fetch_resources, encoding='utf-8')
    if not pdf.err:
        return HttpResponse(result.getvalue(), content_type='application/pdf')
    return None


def render_to_csv(request, order_id):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename=venues.csv'

    # Create a csv writer
    writer = csv.writer(response)

    # Designate The Model
    order = get_object_or_404(Order, pk=order_id)
    supplies_in_order = order.supplyinorder_set.all()

    # Add column headings to the csv file
    writer.writerow(['Назва товару', 'Категорія', 'REF', 'LOT', 'Кількість', 'Строк придатності'])

    # Loop Thu and output
    for supp in supplies_in_order:
        writer.writerow([supp.generalSupply.name, supp.generalSupply.category.name, supp.generalSupply.ref, supp.lot,
                         supp.date_expired])

    return response



@login_required(login_url='login')
@client_sees_only_own(Order, 'order_id')
def orderDetail_add_comment(request):
    order_id = request.POST.get("order_id")
    comment = ""
    if order_id:
        try:
            order = Order.objects.get(pk=order_id)
            comment = order.comment or ""
        except (Order.DoesNotExist, ValueError):
            pass
    return render(request, 'partials/common/comment_input_textfield_area.html', {'order_id': order_id, 'comment': comment})


@login_required(login_url='login')
@client_sees_only_own(Order, 'order_id')
def orderDetail_save_comment(request):
    order_id = request.POST.get("order_id")
    comment_textfield = request.POST.get("comment_textfield")
    if isinstance(comment_textfield, str):
        comment_textfield = comment_textfield.replace("\r\n", "\n").replace("\r", "\n")
    order = Order.objects.get(id=order_id)
    order.comment = comment_textfield
    order.save(update_fields=["comment"])

    print("order_id = ", order_id)
    print("comment_textfield = ", comment_textfield)
    return render(request, 'partials/common/comment_textfield_area.html', {'order': order})


@login_required(login_url='login')
def home_general_supply_info(request, supp_id):
    if not (request.user.groups.filter(name='empl').exists() or request.user.is_staff):
        return HttpResponseForbidden('Немає доступу')
    general_supp = get_object_or_404(
        GeneralSupply.objects.select_related('category'),
        pk=supp_id,
    )
    return render(
        request,
        'partials/modals/supply_info.html',
        {'generalSupp': general_supp},
    )


@login_required(login_url='login')
def order_detail_general_supply_info(request, order_id, supp_id):
    if not (request.user.groups.filter(name='empl').exists() or request.user.is_staff):
        return HttpResponseForbidden('Немає доступу')
    order = get_object_or_404(_order_detail_single(order_id), pk=order_id)
    general_supp = get_object_or_404(
        GeneralSupply.objects.select_related('category'),
        pk=supp_id,
    )
    order_lines = (
        SupplyInOrder.objects.filter(
            supply_for_order_id=order_id,
            generalSupply_id=supp_id,
        )
        .select_related(
            'supply',
            'supply_in_preorder',
            'supply_in_preorder__supply_for_order',
        )
        .order_by('lot', 'id')
    )
    return render(
        request,
        'partials/modals/supply_info.html',
        {
            'generalSupp': general_supp,
            'order': order,
            'order_lines': order_lines,
        },
    )


def _order_detail_print_sheet_data(order_id):
    order = _order_detail_single(order_id).filter(pk=order_id).first()
    if not order:
        return None
    supplies_qs = SupplyInOrder.objects.filter(supply_for_order_id=order_id).select_related(
        'generalSupply',
        'generalSupply__category',
        'supply',
        'supply_in_preorder',
        'supply_in_preorder__supply_for_order',
    )
    supply_groups = _group_order_supplies_for_display(supplies_qs)
    lines = [line for group in supply_groups for line in group['items']]
    return {
        'order': order,
        'supply_groups': supply_groups,
        'total_units': sum(line.count_in_order or 0 for line in lines),
        'is_long': len(lines) > 20,   # не вміщується на один аркуш
    }


def _render_orders_print(request, sheets, back_url):
    # заголовок стає назвою файлу, коли друкують у PDF
    title = f"Замовлення №{sheets[0]['order'].id}" if len(sheets) == 1 else f'Замовлення ({len(sheets)})'
    return render(request, 'supplies/orders/orderDetail_print.html',
                  {'title': title, 'print_orders': sheets, 'back_url': back_url})


@login_required(login_url='login')
def orderDetail_print_bulk(request):
    ids_raw = request.GET.get('ids', '')
    order_ids = []
    for part in ids_raw.split(','):
        part = part.strip()
        if part.isdigit():
            order_ids.append(int(part))

    seen = set()
    print_orders = []
    for order_id in order_ids:
        if order_id in seen or len(print_orders) >= 50:
            continue
        seen.add(order_id)
        if not visible_to(request.user, Order.objects.filter(pk=order_id)).exists():
            continue
        sheet = _order_detail_print_sheet_data(order_id)
        if sheet:
            print_orders.append(sheet)

    return _render_orders_print(request, print_orders, reverse('orders'))


@login_required(login_url='login')
@client_sees_only_own(Order, 'order_id')
def orderDetail_print(request, order_id):
    sheet = _order_detail_print_sheet_data(order_id)
    if not sheet:
        raise Http404

    back_url = f"{reverse('orderDetail', args=[order_id, 0])}?{urlencode({'next': _safe_back_url(request, '/orders')})}"
    return _render_orders_print(request, [sheet], back_url)


def _safe_back_url(request, default):
    """Адреса кнопки «назад» із ?next=: лише сторінки цього сайту."""
    url = request.GET.get('next') or ''
    if url_has_allowed_host_and_scheme(url, allowed_hosts={request.get_host()}):
        return url
    return default


@login_required(login_url='login')
@client_sees_only_own(Order, 'order_id')
def orderDetail(request, order_id, sup_id):
    order = get_object_or_404(_order_detail_single(order_id), pk=order_id)
    supplies_qs = SupplyInOrder.objects.filter(supply_for_order_id=order_id).select_related(
        'generalSupply',
        'generalSupply__category',
        'supply',
        'supply_in_preorder',
        'supply_in_preorder__supply_for_order',
    )
    supply_groups = _group_order_supplies_for_display(supplies_qs)

    back_url = _safe_back_url(request, '/orders')

    return render(request, 'supplies/orders/orderDetail.html',
                  {'title': f'Замовлення № {order_id}', 'order': order, 'back_url': back_url, 'supply_groups': supply_groups,
                   'isOrders': True, 'highlighted_sup_id': sup_id})

@login_required(login_url='login')
@client_sees_only_own(Order, 'order_id')
@transaction.atomic
def order_add_to_preorder(request, order_id):
    order = get_object_or_404(Order.objects.select_related('place'), pk=order_id)
    # Get all general supplies from the order
    order_general_supplies = order.supplyinorder_set.values_list('generalSupply', flat=True).distinct()
    # Get preorders and annotate with hasSupsInOrder
    preorders = order.place.preorder_set.filter(
        Q(state_of_delivery='Awaiting') | 
        Q(state_of_delivery='Partial') | 
        Q(state_of_delivery='accepted_by_customer')
    ).annotate(
        hasSupsInOrder=Exists(
            SupplyInPreorder.objects.filter(
                supply_for_order=OuterRef('pk'),
                generalSupply__in=order_general_supplies
            )
        )
    )
    if request.method == 'POST':
        chosen_id = request.POST.get('selectedPreorder') or ''
        preorder = preorders.filter(pk=chosen_id).first() if chosen_id.isdecimal() else None
        if preorder is None:
            return JsonResponse({'error': 'Виберіть передзамовлення зі списку.'}, status=400)
        order.for_preorder = preorder
        order.save(update_fields=['for_preorder'])
        lines = {}
        for line in preorder.supplyinpreorder_set.select_for_update():
            lines.setdefault(line.generalSupply_id, []).append(line)
        for supp in order.supplyinorder_set.filter(supply_in_preorder=None, generalSupply__isnull=False):
            matching = lines.get(supp.generalSupply_id, [])
            if len(matching) != 1:
                continue  # товару в передзамовленні немає або він там двічі — звʼязувати нема з чим
            line = matching[0]
            supp.supply_in_preorder = line
            supp.save(update_fields=['supply_in_preorder'])
            if order.isComplete:
                # відправлене вже враховане лише для рядків, звʼязаних раніше
                line.count_in_order_current += supp.count_in_order
                line.state_of_delivery = 'Complete' if line.count_in_order_current >= line.count_in_order else 'Partial'
                line.save(update_fields=['count_in_order_current', 'state_of_delivery'])
        if order.isComplete:
            preorder.update_order_state_of_delivery_status()
        return JsonResponse({'success': True})

    return render(request, 'supplies/orders/order_add_to_preorder.html',
                  {'order': order, 'preorders': preorders,
                   'has_choice': any(preorder.pk == order.for_preorder_id for preorder in preorders)})

@login_required(login_url='login')
@client_sees_only_own(PreOrder, 'order_id')
def preorderDetail(request, order_id, sup_id=None):
    order = get_object_or_404(PreOrder.objects.select_related('place__city_ref', 'userCreated'), pk=order_id)
    rows = _preorder_rows(order)
    # Optimize the related orders query
    all_related_orders = _orders_list_queryset(
        Order.objects.filter(
            Q(for_preorder=order) | Q(related_preorders=order)
        ).distinct()
    ).order_by('-id')
    
    if order.isPreorder:
        title = f'Передзамовлення № {order_id}'
    else:
        title = f'Договір № {order_id}'

    return render(request, 'supplies/orders/preorderDetail.html',
                  {'title': title, 'order': order, 'supplies': rows, 'isPreordersTab': True, 'all_related_orders': all_related_orders,
                   'page_back_url': _safe_back_url(request, '/preorders'), 'back_url': request.get_full_path(),
                   'can_edit': _can_edit_preorder_lines(request.user, order),
                   'highlighted_sup_id': sup_id, **_preorder_totals(rows)})


@login_required(login_url='login')
@client_sees_only_own(PreOrder, 'order_id')
def preorder_detail_status_oob(request, order_id):
    order = get_object_or_404(PreOrder, pk=order_id)
    return render(request, 'partials/preorders/preorder_detail_oob_refresh.html',
                  {'order': order, **_preorder_totals(order.supplyinpreorder_set.all())})
    
@login_required(login_url='login')
@client_sees_only_own(PreOrder, 'order_id')
def preorderDetailModal(request, order_id):
    """Вміст вікна перегляду передзамовлення (кошики, деталі замовлення)."""
    order = get_object_or_404(PreOrder.objects.select_related('place__city_ref', 'userCreated'), pk=order_id)
    rows = _preorder_rows(order)
    # «Назад» з замовлення має вести на сторінку, де відкрили вікно, а не на цей фрагмент
    page = urlparse(request.headers.get('referer') or '')
    back_url = reverse('preorderDetail', kwargs={'order_id': order.id})
    if page.netloc == request.get_host() and page.path != request.path:
        back_url = page.path + (f'?{page.query}' if page.query else '')
    return render(request, 'supplies/orders/preorderDetailModal.html', {
        'order': order, 'supplies': rows, 'back_url': back_url, **_preorder_totals(rows)})


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
@transaction.atomic
def preorderDetail_generateOrder(request, order_id):
    """Порівняння передзамовлення зі складом; створює замовлення або бронювання (generate_order.py)."""
    order = get_object_or_404(PreOrder.objects.select_related('place__city_ref', 'userCreated'), pk=order_id)
    orderForm = OrderInCartForm(request.POST or None)

    if request.method == 'POST':
        try:
            if 'create_booked_order' in request.POST:
                create_booking(order, request.POST)
                return redirect(f'/clientsInfo/{order.place.id}/booked_supplies_list')
            if 'create_order' in request.POST:
                if not orderForm.is_valid():
                    raise GenerateOrderError('Перевірте дату відправки й коментар.')
                new_order, is_new = create_order(
                    order, request.POST, request.user,
                    comment=orderForm.cleaned_data['comment'],
                    date_to_send=orderForm.cleaned_data['dateToSend'],
                )
                if is_new:
                    transaction.on_commit(lambda: sendPushMsgCart(new_order))
                return redirect('/orders')
        except GenerateOrderError as error:
            messages.error(request, str(error))

    rows = build_rows(order, request.POST if request.method == 'POST' else None)
    groups = [row['group'] for row in rows]
    return render(request, 'supplies/orders/preorderDetail-generate-order.html', {
        'title': f'Замовлення з передзамовлення № {order_id}',
        'order': order,
        'rows': rows,
        'row_tabs': [
            {'value': '', 'label': 'Всі', 'count': len(rows)},
            {'value': 'pick', 'label': 'Можна зібрати', 'count': groups.count('pick')},
            {'value': 'placed', 'label': 'Уже в замовленні', 'count': groups.count('placed')},
            {'value': 'wait', 'label': 'Немає на складі', 'count': groups.count('wait')},
            {'value': 'done', 'label': 'Поставлено', 'count': groups.count('done')},
        ],
        'can_pick_any': 'pick' in groups,
        'posted': request.POST,
        'uncompleted_orders': order.place.order_set.filter(isComplete=False).order_by('-id'),
        'comment_max': ORDER_COMMENT_MAX,
        'back_url': _safe_back_url(request, '/preorders'),
        'isPreordersTab': True,
    })


def _place_list_for_client_cards(place_qs):
    """Список організацій для карток /clientsInfo: анотації замість N+1 .count() у шаблоні."""
    return (
        place_qs.select_related('city_ref', 'worker_NP')
        .prefetch_related('workers')
        .annotate(
            card_preorder_count=related_count_subquery(PreOrder, 'place_id'),
            card_order_count=related_count_subquery(Order, 'place_id'),
            card_workers_count=related_count_subquery(Workers, 'for_place_id'),
            card_booked_count=related_count_subquery(SupplyInBookedOrder, 'supply_for_place_id'),
            card_servicenote_count=related_count_subquery(ServiceNote, 'for_place_id'),
            card_device_count=related_count_subquery(Device, 'in_place_id'),
        )
        .order_by('-id')
    )


def _place_singleton_for_client_card(place_id):
    """Один Place з тими ж анотаціями — для render_to_string після збереження працівника."""
    return _place_list_for_client_cards(Place.objects.filter(pk=place_id)).first()


def _clients_info_filtered_places(request):
    placeFilter = PlaceFilter(request.GET, queryset=Place.objects.all().order_by('-id'))
    return placeFilter, placeFilter.qs.order_by('-id')


CLIENTS_LIST_PAGE_SIZE = 24

CLIENTS_FILTER_FIELDS = ('isPrivatePlace', 'search', 'city_ref', 'is_has_options_button', 'preorder_filter')


def _clients_list_context(request):
    """Сторінка списку клієнтів: спільне для /clientsInfo і для оновлення фільтрами."""
    placeFilter, place_filtered = _clients_info_filtered_places(request)
    place_page = Paginator(place_filtered, CLIENTS_LIST_PAGE_SIZE).get_page(request.GET.get('page'))
    page_ids = [p.pk for p in place_page.object_list]
    if page_ids:
        annotated_by_id = {
            p.pk: p for p in _place_list_for_client_cards(Place.objects.filter(pk__in=page_ids))
        }
        place_page.object_list = [annotated_by_id[pk] for pk in page_ids if pk in annotated_by_id]
    query = urlencode([
        (key, value) for key in CLIENTS_FILTER_FIELDS for value in request.GET.getlist(key) if value
    ])
    # Українська абетка: порядок у базі залежить від її налаштувань сортування.
    empty, *cities = placeFilter.form.fields['city_ref'].choices
    city_choices = [empty] + sorted(cities, key=lambda choice: uk_sort_key(choice[1]))
    return {
        'clients': place_page, 'placeFilter': placeFilter,
        'clients_query': query, 'city_choices': city_choices,
    }


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
def clientsInfo(request):
    totals = Place.objects.aggregate(
        total=Count('id'), private=Count('id', filter=Q(isPrivatePlace=True)))
    return render(request, 'supplies/clients/clientsList.html', {
        'title': 'Клієнти',
        'isClients': True,
        'client_tabs': [
            {'label': 'Всі', 'value': '', 'count': totals['total']},
            {'label': 'Приватні', 'value': '1', 'count': totals['private']},
            {'label': 'Державні', 'value': '0', 'count': totals['total'] - totals['private']},
        ],
        'selected_options': request.GET.getlist('is_has_options_button'),
        **_clients_list_context(request),
    })


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
def clients_list_refresh(request):
    """Лише список: фільтри й сторінки на /clientsInfo без перезавантаження."""
    context = _clients_list_context(request)
    params = [context['clients_query']] if context['clients_query'] else []
    if context['clients'].number > 1:
        params.append(f"page={context['clients'].number}")
    response = render(request, 'partials/clients/clients_panel.html', context)
    response['HX-Replace-Url'] = '/clientsInfo' + ('?' + '&'.join(params) if params else '')
    return response


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
def clientsInfo_analytics(request):
    _, place_filtered = _clients_info_filtered_places(request)
    return JsonResponse(build_clients_info_analytics(place_filtered))


@login_required(login_url='login')
def serviceNotes(request):
    note_filter = ServiceNotesFilter(
        request.GET, queryset=visible_to(request.user, ServiceNote.objects.order_by('-id')))
    return render(request, 'supplies/service/serviceNotes.html', {
        'title': 'Сервісні записи',
        'notes': Paginator(servicenotes_list_queryset(note_filter.qs), 30).get_page(request.GET.get('page')),
        'filter': note_filter,
        'is_filtered': any(request.GET.get(name) for name in ('q', 'from_user', 'for_place')),
    })


@login_required(login_url='login')
@allowed_users(allowed_roles=['admin', 'empl'])
def analytics_report(request, place_id):
    place = get_object_or_404(Place.objects.select_related('city_ref'), id=place_id)
    return _preorder_analytics_page(request, place, back_url=_clients_back_url(request), isClients=True)


@login_required(login_url='login')
def analytics_preorders_list_for_client(request):
    """Аналітика передзамовлень власної організації клієнта."""
    place = request.user.place_set.select_related('city_ref').order_by('id').first()
    return _preorder_analytics_page(
        request, place, isAnalytics=True, isHome=True,
        booked_list_exist=SupplyInBookedOrder.objects.filter(supply_for_place=place).exists() if place else False)


def _preorder_analytics_page(request, place, **extra):
    report = PreorderAnalytics(place).get_analytics_report() if place else None
    expected = report and report['next_predicted_order']
    return render(request, 'supplies/clients/preorder_analytics.html', {
        'title': 'Аналітика передзамовлень',
        'place': place,
        'report': report,
        'is_overdue': bool(expected) and expected < timezone.localdate(),
        **extra,
    })


def teams_reminders_task():
    from .push_notifications import notify_staff_reminder

    order_to_send_today = Order.objects.filter(dateToSend=date.today(), isComplete=False)
    order_to_send_today_count = order_to_send_today.count()
    if order_to_send_today_count > 0:
        title = f'Відправити замовлень сьогодні: {order_to_send_today_count} шт.'
        order_info = ''
        for order in order_to_send_today:
            order_info += f'№{order.id}: {order.place.name}, {order.place.city_ref.name}\n'
        notify_staff_reminder(title, order_info.strip(), 'reminder_orders')

    current_date = timezone.now().date()
    places_with_preorders = Place.objects.filter(preorder__isnull=False, preorder__isPreorder=True).distinct()
    place_ids = list(places_with_preorders.values_list('pk', flat=True))
    predictions = bulk_predict_next_order_dates(place_ids)
    places_needing_order = [
        pid for pid, predicted in predictions.items()
        if predicted == current_date
    ]
    place_need_preorder_today = Place.objects.filter(id__in=places_needing_order)
    place_need_preorder_today_count = place_need_preorder_today.count()
    if place_need_preorder_today_count > 0:
        title = f'Рекомендовані передзамовлення сьогодні: {place_need_preorder_today_count}'
        place_info = ''
        for place in place_need_preorder_today:
            place_info += f'{place.name}, {place.city_ref.name}\n'
        notify_staff_reminder(title, place_info.strip(), 'reminder_preorders')

def merge_orders(orders, user):
    """
    Merge multiple orders for the same place into a single order.
    
    Args:
        orders: A list of Order objects to merge
        user: The user who is performing the merge
        
    Returns:
        A list of newly created merged orders
    """
    # Step 1: Group orders by place
    orders_by_place = defaultdict(list)
    for order in orders:
        orders_by_place[order.place].append(order)
    
    # Step 2: Create new merged orders for each place
    merged_orders = []
    for place, orders in orders_by_place.items():
        # Only process places with more than 1 order
        if len(orders) <= 1:
            continue
            
        # Initialize aggregated values
        dateToSend = None
        documentsId_aggregated = []
        np_delivery_created_detail_info_aggregated = []
        status_npp_aggregated = []
        comment_aggregated = ''
        
        # Aggregate values from all orders
        for order in orders:
            # Aggregate dateToSend (take the earliest date if multiple exist)
            if order.dateToSend:
                if dateToSend is None or order.dateToSend < dateToSend:
                    dateToSend = order.dateToSend
            
            # Aggregate documentsId arrays
            if order.documentsId:
                documentsId_aggregated.extend(order.documentsId)
            
            # Aggregate comments
            if order.comment:
                comment_aggregated += f'{order.comment}\n'
            if order.npdeliverycreateddetailinfo_set.exists():
                np_delivery_created_detail_info_aggregated.extend(order.npdeliverycreateddetailinfo_set.all())
            if order.statusnpparselfromdoucmentid_set.exists():
                status_npp_aggregated.extend(order.statusnpparselfromdoucmentid_set.all())
        # Create new order for this place
        new_order = Order.objects.create(
            userCreated=user,
            place=place,
            dateCreated=timezone.now().date(),
            isComplete=False,
            comment=comment_aggregated,
            isMerged=True,
            dateToSend=dateToSend,  # This will be None if no orders had a dateToSend
            documentsId=documentsId_aggregated
        )
        new_order.npdeliverycreateddetailinfo_set.add(*np_delivery_created_detail_info_aggregated)
        new_order.statusnpparselfromdoucmentid_set.add(*status_npp_aggregated)
        
        # Extract PreOrder objects from the orders
        preorders = []
        for order in orders:
            if order.for_preorder:
                preorders.append(order.for_preorder)
            # Add all related preorders from each order
            preorders.extend(order.related_preorders.all())

        # Add these PreOrder objects to the related_preorders field
        new_order.related_preorders.add(*preorders)
        
        # Get all SupplyInOrder objects for these orders
        supply_in_orders = SupplyInOrder.objects.filter(supply_for_order__in=orders)
        
        # Separate orders into three categories:
        # 1. Orders with no preorder or booked order (need merging by supply)
        # 2. Orders with preorder (need merging by preorder's supply_for_order)
        # 3. Orders with booked order (need merging by booked order)
        orders_to_merge_by_supply = [sio for sio in supply_in_orders if sio.supply_in_preorder is None and sio.supply_in_booked_order is None]
        orders_with_preorder = [sio for sio in supply_in_orders if sio.supply_in_preorder is not None]
        orders_with_booked = [sio for sio in supply_in_orders if sio.supply_in_booked_order is not None and sio.supply_in_preorder is None]
        
        # 1. Handle orders with no preorder or booked order - merge by supply
        supplies_by_supply = defaultdict(list)
        for supply_in_order in orders_to_merge_by_supply:
            if supply_in_order.supply:
                supplies_by_supply[supply_in_order.supply].append(supply_in_order)
        
        for supply, supply_in_orders_list in supplies_by_supply.items():
            total_count = sum(sio.count_in_order for sio in supply_in_orders_list)
            template_sio = supply_in_orders_list[0]
            
            SupplyInOrder.objects.create(
                count_in_order=total_count,
                generalSupply=template_sio.generalSupply,
                supply=template_sio.supply,
                supply_in_preorder=template_sio.supply_in_preorder,
                supply_for_order=new_order,
                supply_in_booked_order=template_sio.supply_in_booked_order,
                lot=template_sio.lot,
                date_expired=template_sio.date_expired,
                date_created=template_sio.date_created,
                internalName=template_sio.internalName,
                internalRef=template_sio.internalRef
            )
        
        # 2. Handle orders with preorder - merge by preorder's supply_for_order
        preorders_by_key = defaultdict(list)
        for sio in orders_with_preorder:
            # Get the PreOrder associated with this SupplyInPreorder
            # бронь окремо від складу: бронювання зменшується на кількість свого рядка
            key = (sio.supply_in_preorder, sio.supply, sio.supply_in_booked_order)
            preorders_by_key[key].append(sio)
            
        for sio_list in preorders_by_key.values():
            total_count = sum(sio.count_in_order for sio in sio_list)
            template_sio = sio_list[0]
            
            SupplyInOrder.objects.create(
                count_in_order=total_count,
                generalSupply=template_sio.generalSupply,
                supply=template_sio.supply,
                supply_in_preorder=template_sio.supply_in_preorder,
                supply_for_order=new_order,
                supply_in_booked_order=template_sio.supply_in_booked_order,
                lot=template_sio.lot,
                date_expired=template_sio.date_expired,
                date_created=template_sio.date_created,
                internalName=template_sio.internalName,
                internalRef=template_sio.internalRef
            )
        
        # 3. Handle orders with booked order - merge by booked order
        booked_by_key = defaultdict(list)
        for sio in orders_with_booked:
            booked_by_key[sio.supply_in_booked_order].append(sio)
        
        for booked_order, sio_list in booked_by_key.items():
            total_count = sum(sio.count_in_order for sio in sio_list)
            template_sio = sio_list[0]
            
            SupplyInOrder.objects.create(
                count_in_order=total_count,
                generalSupply=template_sio.generalSupply,
                supply=template_sio.supply,
                supply_in_preorder=template_sio.supply_in_preorder,
                supply_for_order=new_order,
                supply_in_booked_order=booked_order,
                lot=template_sio.lot,
                date_expired=template_sio.date_expired,
                date_created=template_sio.date_created,
                internalName=template_sio.internalName,
                internalRef=template_sio.internalRef
            )

        merged_orders.append(new_order)
        sendPushMsgCart(new_order)
        for order in orders:
            order.delete()
    
    return merged_orders

@login_required
@allowed_users(allowed_roles=['admin', 'empl'])
def preorder_items_table(request, place_id):
    place = get_object_or_404(Place, id=place_id)
    
    # Отримуємо всі передзамовлення для цього місця
    preorders = PreOrder.objects.filter(place=place).order_by('-dateCreated')
    
    # Отримуємо всі товари з передзамовлень, згруповані за generalSupply
    preorder_items = SupplyInPreorder.objects.filter(
        supply_for_order__in=preorders
    ).values(
        'generalSupply',
        'generalSupply__name',
        'generalSupply__ref',
        'generalSupply__SMN_code',
        'generalSupply__package_and_tests',
        'generalSupply__category__name'
    ).annotate(
        total_quantity=Sum('count_in_order'),
        avg_quantity=Avg('count_in_order'),
        last_order_date=Max('supply_for_order__dateCreated'),
        order_count=Count('supply_for_order', distinct=True)  # Count of unique orders for each item
    ).order_by('-total_quantity')
    
    context = {
        'title': f'Статистика всіх замовлених товарів в передзамовленнях для:\n{place.get_place_name()}',
        'place': place,
        'preorder_items': preorder_items}
    return render(request, 'supplies/preorder_items_table.html', context)

@login_required
@allowed_users(allowed_roles=['admin', 'empl'])


@login_required
def staff_users_last_seen(request):
    if not request.user.is_staff:
        return HttpResponseForbidden('Доступ лише для staff.')
    ordering = (F('last_seen').desc(nulls_last=True), 'username')
    client_users = CustomUser.objects.filter(groups__name='client').distinct().order_by(*ordering)
    staff_users = CustomUser.objects.exclude(groups__name='client').order_by(*ordering)
    return render(request, 'supplies/staff/users_last_seen.html', {
        'title': 'Остання активність користувачів',
        'client_users': client_users,
        'staff_users': staff_users,
    })


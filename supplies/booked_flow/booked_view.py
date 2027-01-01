
from django.shortcuts import render, get_object_or_404, redirect
from django.http import HttpResponseRedirect, HttpResponse
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.core.exceptions import PermissionDenied
from django.db.models import Count, F, Sum
from django.contrib import messages
from django.db.models.functions import Greatest
from django.views.decorators.http import require_http_methods, require_POST
from django_htmx.http import trigger_client_event
from xlsxwriter.workbook import Workbook
from ..analytics import build_booked_supplies_analytics
from ..models import *
from ..access import client_sees_only_own, visible_to
from ..np_waybills import delete_order_waybills
from ..generate_order import ORDER_COMMENT_MAX, GenerateOrderError, booked_cart_rows, create_order_from_booked_cart
from ..serializers import *
from ..filters import *
from ..forms import *
from ..tasks import *
from ..views import *
from ..views import _cart_back_url, _safe_back_url
from ..topbar_cart_counts import topbar_cart_count_context
from urllib.parse import urlencode, urlparse
from django.utils.http import url_has_allowed_host_and_scheme

def _booked_supply_rows_queryset(qs):
    """Рядки броні в таблиці: select_related замість N+1 на supply, place, category, cart."""
    return qs.select_related(
        'generalSupply',
        'generalSupply__category',
        'supply',
        'supply_for_place',
        'supply_in_preorder',
        'bookedsupplyinorderincart',
    ).order_by('generalSupply__name', 'id')


def _staff_only(request):
    """Змінює бронь лише персонал: клієнт бачить свою бронь і додає її в кошик."""
    if not request.user.is_staff:
        raise PermissionDenied


def _locked_booking(pk):
    """Бронювання з партією, заблоковані до кінця транзакції; без зв'язаної партії — 404."""
    booked = get_object_or_404(SupplyInBookedOrder.objects.select_for_update(), pk=pk)
    booked.supply = get_object_or_404(Supply.objects.select_for_update(), pk=booked.supply_id)
    return booked


def _booked_row_response(request, booked):
    """Свіжий рядок товару з усіма його партіями; порожня відповідь прибирає рядок."""
    supply_list = list(_booked_supply_rows_queryset(SupplyInBookedOrder.objects.filter(
        generalSupply=booked.generalSupply_id, supply_for_place=booked.supply_for_place_id)))
    if supply_list:
        response = render(request, 'booked_flow/booked_supply_list_item.html',
                          {'el': supply_list[0].generalSupply, 'supply_list': supply_list})
    else:
        response = HttpResponse(status=200)
    trigger_client_event(response, 'subscribe-booked-cart-badge-count', {})
    trigger_client_event(response, 'booked-changed', {}, after='settle')
    return response


def _release_booking(booked):
    """Знімає бронь і повертає товар у вільний залишок.

    Те, що вже лежить у замовленні (countOnHold), лишається заброньованим: інакше ці штуки
    стали б вільними на складі, хоча замовлення на них ще чекає.
    """
    in_orders = booked.countOnHold or 0
    released = (booked.count_in_order or 0) - in_orders
    BookedSupplyInOrderInCart.objects.filter(supply=booked).delete()
    if released > 0:
        Supply.objects.filter(pk=booked.supply_id).update(countOnHold=Greatest(F('countOnHold') - released, 0))
    if in_orders:
        if released > 0:
            booked.count_in_order = in_orders
            booked.save(update_fields=['count_in_order'])
    else:
        booked.delete()


def _drop_empty_booked_carts(place_id):
    BookedOrderInCart.objects.filter(place=place_id, bookedsupplyinorderincart__isnull=True).delete()


def _booked_cart_for(place, user):
    return (BookedOrderInCart.objects.filter(place=place).order_by('id').first()
            or BookedOrderInCart.objects.create(userCreated=user, place=place))


def _put_in_booked_cart(cart, booked, count):
    BookedSupplyInOrderInCart.objects.update_or_create(supply=booked, defaults={
        'count_in_order': count,
        'supply_for_order': cart,
        'lot': booked.lot,
        'date_created': booked.date_created,
        'date_expired': booked.date_expired,
    })


@login_required(login_url='login')
@client_sees_only_own(Place, 'client_id')
def booked_supplies_list(request, client_id):
    isClient = request.user.isClient()
    place = get_object_or_404(Place.objects.select_related('city_ref'), pk=client_id)
    all_booked = SupplyInBookedOrder.objects.filter(supply_for_place=place)

    suppFilter = BookedSuppliesFilter(request.GET, queryset=_booked_supply_rows_queryset(all_booked))
    # лише категорії, з яких щось заброньовано
    suppFilter.form.fields['category'].queryset = Category.objects.filter(
        id__in=all_booked.values('generalSupply__category')).order_by('name')
    supplies_list = suppFilter.qs

    if request.method == 'POST':
        if 'delete_all_sups' in request.POST:
            _staff_only(request)
            with transaction.atomic():
                for pk in list(supplies_list.order_by('id').values_list('id', flat=True)):
                    _release_booking(_locked_booking(pk))
                _drop_empty_booked_carts(place.id)
        elif 'add_all_sups_to_cart' in request.POST:
            available = [b for b in supplies_list if b.count_not_in_orders > 0]
            if available:
                with transaction.atomic():
                    booked_cart = _booked_cart_for(place, request.user)
                    for booked_sup in available:
                        _put_in_booked_cart(booked_cart, booked_sup, booked_sup.count_not_in_orders)
                return redirect(f'/booked_cart_details/{booked_cart.id}?{urlencode({"next": request.get_full_path()})}')
        return redirect(request.get_full_path())

    if 'xls_button' in request.GET:
        response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = f"attachment; filename=Booked_Supplies_List.xlsx"

        row_num = 3

        wb = Workbook(response, {'in_memory': True})
        ws = wb.add_worksheet(f'bkd_sup_list_for_{place.id}')
        format = wb.add_format({'bold': True})
        format.set_font_size(16)

        columns_table = [{'header': '№'},
                         {'header': 'Назва товару'},
                         {'header': 'Пакування/Тести'},
                         {'header': 'SMN Code'},
                         {'header': 'REF'},
                         {'header': 'LOT'},
                         {'header': 'К-ть'},
                         {'header': 'Тер.прид.'},
                         {'header': 'Категорія'}
                         ]

        ws.write(0, 0,
                 f'Загальний список заброньованих товарів для {place.get_place_name()}',
                 format)

        format = wb.add_format({'num_format': 'dd.mm.yyyy'})
        format.set_font_size(12)

        for row in supplies_list:
            row_num += 1
            name = ''
            smn = ''
            package = ''
            ref = ''
            lot = ''
            category = ''
            name = row.generalSupply.name
            category = row.generalSupply.category.name if row.generalSupply.category else ''
            if row.generalSupply.ref:
                ref = row.generalSupply.ref
            if row.generalSupply.SMN_code:
                smn = row.generalSupply.SMN_code
            if row.generalSupply.package_and_tests:
                package = row.generalSupply.package_and_tests
            lot = row.supply.supplyLot or ''
            count = row.count_in_order
            date_expired = row.date_expired.strftime("%d.%m.%Y") if row.date_expired else ''

            val_row = [name, package, smn, ref, lot, count, date_expired, category]

            for col_num in range(len(val_row)):
                ws.write(row_num, 0, row_num - 3)
                ws.write(row_num, col_num + 1, str(val_row[col_num]), format)

        ws.set_column(0, 0, 5)
        ws.set_column(1, 1, 35)
        ws.set_column(2, 5, 15)
        ws.set_column(6, 7, 10)
        ws.set_column(8, 8, 15)

        ws.add_table(3, 0, suppFilter.qs.count() + 3, len(columns_table) - 1, {'columns': columns_table})
        wb.close()
        return response


    booked_list_exist_for_nav = False
    if isClient:
        pid = request.user.get_user_place_id()
        if pid != "NO EXIST":
            booked_list_exist_for_nav = SupplyInBookedOrder.objects.filter(supply_for_place_id=pid).exists()

    grouped_supplies = {}
    for booked_sup in supplies_list:
        grouped_supplies.setdefault(booked_sup.generalSupply, []).append(booked_sup)

    return render(request, 'booked_flow/booked_supplies_list.html', {
        'title': 'Ваші заброньовані товари' if isClient else f'Заброньовані товари: {place.name}',
        'isBookedList': True, 'isHome': isClient, 'isClients': not isClient,
        'isAll': False, 'isAnalytics': False,
        'suppFilter': suppFilter,
        'supplies': supplies_list,
        'general_supply_list': grouped_supplies,
        'filtered': any(request.GET.get(key) for key in suppFilter.filters),
        'for_place': place,
        'back_url': _safe_back_url(request, '/clientsInfo'),
        'booked_list_exist': booked_list_exist_for_nav,
        'booked_analytics': build_booked_supplies_analytics(suppFilter.qs),
    })


@require_POST
@client_sees_only_own(SupplyInBookedOrder, 'sup_id')
@transaction.atomic
def add_sup_to_booked_cart(request, sup_id):
    booked_sup = _locked_booking(sup_id)
    if booked_sup.free_count > 0:
        in_cart = BookedSupplyInOrderInCart.objects.filter(supply=booked_sup).first()
        cart = in_cart.supply_for_order if in_cart else None
        _put_in_booked_cart(cart or _booked_cart_for(booked_sup.supply_for_place, request.user), booked_sup,
                            (in_cart.count_in_order or 0) + 1 if in_cart else 1)
    return _booked_row_response(request, booked_sup)


@login_required(login_url='login')
def booked_cart_badge_count_refresh(request):
    hx_current_url = request.headers.get('HX-Current-URL', '')
    parsed_url = urlparse(hx_current_url) if hx_current_url else None
    next_url = '/'
    if parsed_url and parsed_url.path:
        is_service_url = parsed_url.path == '/booked-cart-badge-count'
        if not is_service_url:
            next_url = parsed_url.path
            if parsed_url.query:
                next_url = f'{next_url}?{parsed_url.query}'
    return render(
        request,
        'booked_flow/booked-cart-badge.html',
        {'booked_next_url': next_url, **topbar_cart_count_context(request)},
    )


@client_sees_only_own(BookedOrderInCart, 'booked_cart_id')
def booked_cart_details(request, booked_cart_id):
    """Кошик броні: кількість кожної позиції, нове замовлення або додавання до відкритого."""
    booked_cart = BookedOrderInCart.objects.select_related('place__city_ref', 'userCreated').filter(
        id=booked_cart_id).first()
    if booked_cart is None:
        return redirect(_cart_back_url(request, '/'))
    place = booked_cart.place
    back_url = _cart_back_url(request, f'/clientsInfo/{place.id}/booked_supplies_list')

    if request.method == 'POST':
        if 'delete' in request.POST:
            booked_cart.delete()
            return redirect(back_url)
        form = OrderInCartForm(request.POST)
        try:
            if not form.is_valid():
                raise GenerateOrderError('Перевірте дату відправки й коментар.')
            with transaction.atomic():
                order, is_new = create_order_from_booked_cart(
                    booked_cart.id, request.POST, request.user,
                    comment=form.cleaned_data['comment'], date_to_send=form.cleaned_data['dateToSend'])
                if is_new:
                    transaction.on_commit(lambda: sendPushMsgCart(order))
            return redirect('/orders')
        except GenerateOrderError as error:
            messages.error(request, str(error))

    isClient = request.user.isClient()
    return render(request, 'booked_flow/booked_cart.html', {
        'title': f'Кошик броні: {place.name}',
        'cart': booked_cart,
        'place': place,
        'rows': booked_cart_rows(booked_cart, request.POST if request.method == 'POST' else None),
        'uncompleted_orders': visible_to(request.user, place.order_set.filter(isComplete=False)).order_by('-id'),
        'posted': request.POST,
        'comment_max': ORDER_COMMENT_MAX,
        'back_url': back_url,
        'isClients': not isClient, 'isHome': isClient,
    })


@login_required(login_url='login')
def booked_carts_list(request):
    booked_carts = visible_to(request.user, BookedOrderInCart.objects.all()).select_related(
        'place__city_ref', 'userCreated').annotate(
        items=Count('bookedsupplyinorderincart'), units=Sum('bookedsupplyinorderincart__count_in_order'),
    ).order_by('-id')
    isClient = request.user.isClient()
    return render(request, 'booked_flow/all_booked_carts_list.html', {
        'title': 'Кошики броні', 'booked_carts': booked_carts,
        'back_url': _safe_back_url(request, '/'), 'isClients': not isClient, 'isHome': isClient})


def _change_booking(request, delta):
    _staff_only(request)
    booked = _locked_booking(request.POST.get('del_sup_id'))
    supply = booked.supply
    # Мінус не чіпає того, що вже в замовленні чи кошику; плюс — лише за вільного залишку.
    allowed = booked.free_count > 0 if delta < 0 else (supply.count or 0) > (supply.countOnHold or 0)
    if allowed:
        supply.countOnHold = max((supply.countOnHold or 0) + delta, 0)
        supply.save(update_fields=['countOnHold'])
        booked.count_in_order = (booked.count_in_order or 0) + delta
        if booked.count_in_order:
            booked.save(update_fields=['count_in_order'])
        else:
            booked.delete()
    return _booked_row_response(request, booked)


@require_POST
@client_sees_only_own(SupplyInBookedOrder, 'del_sup_id')
@transaction.atomic
def minus_from_booked_supply_list_item(request):
    return _change_booking(request, -1)


@require_POST
@client_sees_only_own(SupplyInBookedOrder, 'del_sup_id')
@transaction.atomic
def plus_from_booked_supply_list_item(request):
    return _change_booking(request, 1)


@require_http_methods(['POST', 'DELETE'])
@client_sees_only_own(SupplyInBookedOrder, 'sup_id')
@transaction.atomic
def delete_sup_from_booked_sups(request, sup_id):
    _staff_only(request)
    booked_sup = _locked_booking(sup_id)
    _release_booking(booked_sup)
    _drop_empty_booked_carts(booked_sup.supply_for_place_id)
    return _booked_row_response(request, booked_sup)


@client_sees_only_own(Order, 'order_id')
def convert_order_to_booked_order(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    waybill_errors = delete_order_waybills(order)   # замовлення зникне, накладні мають зникнути з ним
    if waybill_errors:
        messages.error(request, 'Замовлення не перенесено в бронювання, бо лишилися накладні Нової Пошти. ' + ' '.join(waybill_errors))
        return redirect('orderDetail', order.id, 0)
    supplies_in_order = order.supplyinorder_set.all()
    for s in supplies_in_order:
        try:
            supInOrder = SupplyInBookedOrder.objects.get(supply=s.supply, supply_in_preorder=s.supply_in_preorder,
                                                         supply_for_place=order.place)
            supInOrder.count_in_order += s.count
        except:
            supInOrder = SupplyInBookedOrder(
                count_in_order=s.count_in_order,
                generalSupply=s.generalSupply,
                supply=s.supply,
                supply_for_place=order.place,
                supply_in_preorder=s.supply_in_preorder,
                lot=s.supply.supplyLot,
                date_expired=s.supply.expiredDate,
                date_created=s.supply.dateCreated,
                internalName=s.generalSupply.name,
                internalRef=s.generalSupply.ref
            )
        supInOrder.save()
        s.delete()
    if order.supplyinorder_set.count() == 0:
       order.delete()
    return redirect('/orders')

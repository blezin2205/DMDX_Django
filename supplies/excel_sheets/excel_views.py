"""Excel export/import views and helpers extracted from views.py."""
import datetime
from collections import OrderedDict, defaultdict

import pandas as pd
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Avg, Count, ExpressionWrapper, F, IntegerField, Max, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from googletrans import Translator

from supplies.analytics import PreorderAnalytics
from supplies.excel_sheets.report import (
    CATEGORY, COUNT, DATE, EXPIRES, LOT, NAME, NUMBER, PACKAGE, REF, SMN, Report, product_cells, row_height,
    totals_line,
)
from supplies.access import client_sees_only_own, team_only, visible_to
from supplies.decorators import allowed_users
from supplies.filters import DeviceFilter
from supplies.models import (
    Category,
    City,
    Device,
    GeneralSupply,
    Order,
    Place,
    PreOrder,
    Supply,
    SupplyInBookedOrder,
    SupplyInOrder,
    SupplyInPreorder,
)
from supplies.order_merge import can_merge
from supplies.query_utils import devices_list_queryset, orders_with_unsent_np_document


def _group_order_supplies_for_display(supplies_qs):
    """Групує SupplyInOrder за generalSupply для вкладеної таблиці (як home)."""
    buckets = OrderedDict()
    for item in supplies_qs.order_by('generalSupply__category_id', 'generalSupply__name'):
        key = item.generalSupply_id if item.generalSupply_id else -item.pk
        buckets.setdefault(key, []).append(item)

    return [{'counter': idx, 'items': items} for idx, items in enumerate(buckets.values(), start=1)]


def export_child_supplies_xlsx(supplies, title, use_available_count=False):
    """Склад: партії з поточної вибірки."""
    rows = []
    for supply in supplies:
        name, package, category, ref, smn = product_cells(supply.general_supply, supply.name, supply.ref)
        count = supply.count or 0
        if use_available_count:
            count -= supply.countOnHold or 0
        rows.append([name, package, smn, ref, supply.supplyLot, count, supply.expiredDate, category, supply.dateCreated])
    report = Report(f'{title} {timezone.localdate():%d.%m.%Y}')
    report.add_table('Склад', [('title', title), ('info', totals_line(len(rows), sum(row[5] for row in rows)))],
                     [NAME, PACKAGE, SMN, REF, LOT, COUNT, EXPIRES, CATEGORY, ('Оновлено', 13, DATE)], rows)
    return report.finish()


def export_selected_orders_to_xlsx(selected_orders):
    """Аркуш на кожну організацію; однакові партії з її замовлень — одним рядком.

    Дані беремо з рядків замовлення, а не зі складу: після відправки партії на складі може вже не бути.
    """
    orders_by_place = defaultdict(list)
    for order in selected_orders.select_related('place__city_ref').order_by('id'):
        orders_by_place[order.place].append(order)

    report = Report(f'Замовлення {timezone.localtime():%d.%m.%Y %H-%M}')
    for place, orders in orders_by_place.items():
        merged = {}
        for line in _order_lines(SupplyInOrder.objects.filter(supply_for_order__in=orders)):
            key = (line.generalSupply_id or line.internalName, line.lot, line.date_expired)
            if key in merged:
                merged[key].count_in_order += line.count_in_order or 0
            else:
                line.count_in_order = line.count_in_order or 0
                merged[key] = line
        name = place.name if place else 'Без організації'
        numbers = ', '.join(f'№{order.pk}' for order in orders)
        _write_order_sheet(report, name, [
            ('title', ', '.join(filter(None, [name, _order_detail_xls_place_city(place)]))),
            ('info', f'Замовлення: {numbers}'),
        ], list(merged.values()))
    if not orders_by_place:
        report.add_table('Замовлення', [('title', 'Вибраних замовлень уже немає')], [NAME], [])
    return report.finish()


def register_exls_selected_buttons(request):
    """Кнопки масових дій для вибраних замовлень. Дії НП — лише якщо серед них є накладні."""
    selected_orders = request.POST.getlist('register_exls_selected_buttons')
    np_count = deletable_waybill_count = send_count = 0
    merge_button_available = False
    if selected_orders:
        orders = Order.objects.filter(pk__in=selected_orders, isComplete=False).prefetch_related(
            'npdeliverycreateddetailinfo_set', 'statusnpparselfromdoucmentid_set')
        send_count = len(orders)
        deletable_waybill_count = sum(waybill.is_deletable for order in orders for waybill in order.waybills())
        np_count = orders_with_unsent_np_document(Order.objects.filter(pk__in=selected_orders)).count()
        merge_button_available = can_merge(Order.objects.filter(pk__in=selected_orders))
    return render(request, 'partials/register_butons_for_seelcted_orders.html', {
        'cheked': len(selected_orders) > 0,
        'merge_button_available': merge_button_available,
        'np_count': np_count,
        'send_count': send_count,
        'deletable_waybill_count': deletable_waybill_count,
    })


def _preorder_debt_lines(preorder_ids):
    """{передзамовлення: [(рядок, скільки ще треба поставити)]} — лише рядки, де щось лишилося.

    Не рахуємо поставлене, заброньоване і те, що вже лежить у невідправлених замовленнях.
    """
    lines = list(SupplyInPreorder.objects.filter(supply_for_order__in=preorder_ids)
                 .select_related('generalSupply__category').order_by('id'))
    booked = dict(SupplyInBookedOrder.objects.filter(supply_in_preorder__supply_for_order__in=preorder_ids)
                  .order_by().values_list('supply_in_preorder').annotate(Sum('count_in_order')))
    # узяте з броні вже враховано в самій броні
    in_orders = dict(SupplyInOrder.objects.filter(
        supply_in_preorder__supply_for_order__in=preorder_ids, supply_for_order__isComplete=False,
        supply_in_booked_order=None).order_by().values_list('supply_in_preorder').annotate(Sum('count_in_order')))
    result = defaultdict(list)
    for line in lines:
        debt = ((line.count_in_order or 0) - line.delivered_count
                - (booked.get(line.pk) or 0) - (in_orders.get(line.pk) or 0))
        if debt > 0:
            result[line.supply_for_order_id].append((line, debt))
    return result


PREORDER_XLS_COLUMNS = [NAME, CATEGORY, PACKAGE, REF, SMN]


def _preorder_xls_cells(general):
    name, package, category, ref, smn = product_cells(general)
    return [name, category, package, ref, smn]


def generate_list_of_xls_from_preorders_list(preorder_ids, all_items=False):
    """Аркуш на кожне передзамовлення; якщо їх кілька — спершу «Зведено» із сумою за товарами.

    all_items — увесь список, інакше лише те, що ще треба поставити. Передзамовлення, де поставляти
    нічого, окремого аркуша не мають: їх перелічено на «Зведено».
    """
    preorders = list(PreOrder.objects.filter(pk__in=preorder_ids).select_related('place__city_ref').order_by('-id'))
    ids = [preorder.pk for preorder in preorders]
    if all_items:
        lines = defaultdict(list)
        for line in (SupplyInPreorder.objects.filter(supply_for_order__in=ids)
                     .select_related('generalSupply__category').order_by('id')):
            lines[line.supply_for_order_id].append((line, line.count_in_order or 0))
    else:
        lines = _preorder_debt_lines(ids)

    if len(preorders) == 1:
        filename = f'{_preorder_xls_title(preorders[0])} {"весь список" if all_items else "до поставки"}'
    else:
        filename = f'Передзамовлення {timezone.localtime():%d.%m.%Y %H-%M}'
    report = Report(filename)
    if len(preorders) != 1:
        _write_preorders_summary(report, preorders, lines)
    for preorder in preorders:
        if lines[preorder.pk] or len(preorders) == 1:
            _write_preorder_sheet(report, preorder, lines[preorder.pk], all_items)
    return report.finish()


def _preorder_xls_title(preorder):
    return f'{"Передзамовлення" if preorder.isPreorder else "Договір"} №{preorder.pk}'


def _write_preorders_summary(report, preorders, lines):
    """Кожен товар одним рядком: скільки його треба разом і для яких передзамовлень."""
    goods = {}
    for preorder in preorders:
        for line, count in lines[preorder.pk]:
            general, counts = goods.setdefault(line.generalSupply_id, (line.generalSupply, OrderedDict()))
            counts[preorder.pk] = counts.get(preorder.pk, 0) + count
    rows = sorted((
        [*_preorder_xls_cells(general), sum(counts.values()),
         ', '.join(f'№{pk}: {count}' for pk, count in counts.items())]
        for general, counts in goods.values()), key=lambda row: (row[1].lower(), row[0].lower()))
    heading = [
        ('title', f'Зведено за передзамовленнями: {len(preorders)}'),
        ('info', totals_line(len(rows), sum(row[5] for row in rows))),
        ('info', PREORDER_XLS_NOTE),
    ]
    nothing = [f'№{preorder.pk}' for preorder in preorders if not lines[preorder.pk]]
    if nothing:
        heading.append(('info', f'Немає що поставляти: {", ".join(nothing)}'))
    report.add_table('Зведено', heading, [*PREORDER_XLS_COLUMNS, COUNT, ('Передзамовлення: к-ть', 40)], rows)


PREORDER_XLS_NOTE = 'Лише те, що ще треба поставити: без заброньованого і без товару в невідправлених замовленнях.'


def _write_preorder_sheet(report, preorder, lines, all_items):
    place = preorder.place.name if preorder.place else 'Без організації'
    place = ', '.join(filter(None, [place, _order_detail_xls_place_city(preorder.place)]))
    created = f' від {preorder.dateCreated:%d.%m.%Y}' if preorder.dateCreated else ''
    heading = [('title', f'{_preorder_xls_title(preorder)} — {place}{created}')]
    if preorder.comment:
        heading.append(('info', f'Коментар: {preorder.comment}'))
    heading.append(('info', totals_line(len(lines), sum(count for _, count in lines))))
    if not all_items:
        heading.append(('info', PREORDER_XLS_NOTE if lines else 'Поставляти вже нічого.'))
    report.add_table(f'№{preorder.pk}', heading,
                     [*PREORDER_XLS_COLUMNS, COUNT if all_items else ('До поставки', 11, '#,##0')],
                     [[*_preorder_xls_cells(line.generalSupply), count] for line, count in lines])


@client_sees_only_own(Order, 'order_id')
def render_to_xls(request, order_id):
    order = get_object_or_404(
        Order.objects.select_related(
            'place',
            'place__city_ref',
            'userCreated',
            'userSent',
            'for_preorder',
        ).prefetch_related(
            'related_preorders',
            'npdeliverycreateddetailinfo_set',
            'statusnpparselfromdoucmentid_set',
        ),
        pk=order_id,
    )
    place = ' '.join(filter(None, [order.place.name if order.place else '', _order_detail_xls_place_city(order.place)]))
    report = Report(f'Замовлення №{order_id} {place}')
    _write_order_sheet(report, f'№{order_id}', _order_detail_xls_header_lines(order),
                       _order_lines(order.supplyinorder_set.all()))
    return report.finish()


@client_sees_only_own(PreOrder, 'order_id')
def preorder_render_to_xls(request, order_id):
    return generate_list_of_xls_from_preorders_list([order_id])

@client_sees_only_own(PreOrder, 'order_id')
def preorder_render_to_xls_all_items(request, order_id):
    return generate_list_of_xls_from_preorders_list([order_id], all_items=True)

@login_required(login_url='login')
def devices_render_to_xls(request):
    """Пристрої з поточної вибірки."""
    devices = DeviceFilter(
        request.GET, queryset=devices_list_queryset(visible_to(request.user, Device.objects.order_by('-id')))).qs
    rows = [[
        device.general_device.name if device.general_device else '', device.serial_number,
        _order_detail_xls_place_city(device.in_place), device.in_place.name if device.in_place else '',
        device.date_installed,
    ] for device in devices]
    report = Report(f'Список пристроїв {timezone.localdate():%d.%m.%Y}')
    report.add_table('Список пристроїв', [('title', 'Список пристроїв DIAMEDIX Ukraine'), ('info', f'Пристроїв: {len(rows)}')], [
        ('Назва', 28), ('Серійний номер', 24), ('Місто клієнта', 22), ('Назва клієнта', 60),
        ('Дата встановлення', 20, DATE)], rows)
    return report.finish()


# Англійський експорт пристроїв поки вимкнено (кнопка на сторінці неактивна, адреса в urls.py закоментована).
# Переклад іде окремим запитом до Google на кожне місто й організацію, тож 117 пристроїв займали понад хвилину,
# а Heroku обриває запит після 30 секунд. Перш ніж вмикати, переклади треба десь зберігати.
#
# @login_required(login_url='login')
# def devices_render_to_xls_en(request):
#     devices = DeviceFilter(
#         request.GET, queryset=devices_list_queryset(visible_to(request.user, Device.objects.order_by('-id')))).qs
#     translator = Translator()
#     rows = []
#     for device in devices:
#         city = _order_detail_xls_place_city(device.in_place)
#         try:
#             city = translator.translate(city, src='uk', dest='en').text if city else ''
#         except Exception:
#             pass   # без перекладу лишається українська назва
#         rows.append([
#             device.general_device.name if device.general_device else '', device.serial_number, city,
#             device.in_place.get_place_name_en() if device.in_place else '', device.date_installed])
#     report = Report(f'Devices List {timezone.localdate():%d.%m.%Y}')
#     report.add_table('Devices List', [('title', 'Devices List DIAMEDIX Ukraine')], [
#         ('Name', 28), ('S/N', 24), ('Customer City', 22), ('Customer Name', 60), ('Date Installed', 15, DATE)], rows)
#     return report.finish()


ORDER_XLS_COLUMNS = [NUMBER, NAME, PACKAGE, CATEGORY, REF, SMN, LOT, COUNT, EXPIRES]


def _order_lines(queryset):
    return list(queryset.select_related('generalSupply__category').order_by(
        'generalSupply__category_id', 'generalSupply__name', 'internalName', 'id'))


def _write_order_sheet(report, sheet_name, heading, lines):
    """Один товар — один № і назва; кожен LOT — окремий рядок з однаковим тлом."""
    groups = OrderedDict()
    for line in lines:
        groups.setdefault(line.generalSupply_id or -line.pk, []).append(line)
    heading = [*heading, ('info', totals_line(len(groups), sum(line.count_in_order or 0 for line in lines)))]
    np_from = next((i for i, (kind, _) in enumerate(heading) if kind == 'blank'), None)
    if np_from is not None:   # підсумок — перед відомостями про накладні
        heading.insert(np_from, heading.pop())

    sheet = report.sheet(sheet_name)
    widths = [width for _, width, *_ in ORDER_XLS_COLUMNS]
    top = row = report.heading(sheet, heading, widths)
    report.header(sheet, top, ORDER_XLS_COLUMNS)
    for number, items in enumerate(groups.values(), start=1):
        band = number % 2 == 0
        cells = [number, *product_cells(items[0].generalSupply, items[0].internalName, items[0].internalRef)]
        first, last = row + 1, row + len(items)
        for col, value in enumerate(cells):
            if len(items) > 1:
                sheet.merge_range(first, col, last, col, value, report.cell(band))
            else:
                sheet.write(first, col, value, report.cell(band))
        # Excel не підбирає висоту об'єднаних комірок сам
        height = row_height(*((text, int(width * .9)) for text, width in zip(cells[1:], widths[1:])), line_height=16)
        for line in items:
            row += 1
            sheet.write(row, 6, line.lot or '', report.cell(band))
            sheet.write(row, 7, line.count_in_order or 0, report.cell(band, COUNT[2]))
            sheet.write(row, 8, line.date_expired or '', report.cell(band, DATE))
            sheet.set_row(row, max(height / len(items), 17))
    if groups:
        sheet.autofilter(top, 0, row, len(ORDER_XLS_COLUMNS) - 1)


def _order_detail_xls_user_name(user):
    if not user:
        return ''
    return ' '.join(part for part in (user.first_name or '', user.last_name or '') if part).strip()


def _order_detail_xls_place_city(place):
    if not place:
        return ''
    if place.city_ref_id and place.city_ref:
        return place.city_ref.name
    return place.city or ''


def _order_detail_xls_header_lines(order):
    lines = []
    place = order.place
    city = _order_detail_xls_place_city(place)
    place_name = place.name if place else ''
    created = order.dateCreated.strftime('%d.%m.%Y') if order.dateCreated else ''
    lines.append(('title', f'Замовлення №{order.id} — {place_name}, {city} від {created}'))

    creator = _order_detail_xls_user_name(order.userCreated)
    if creator:
        lines.append(('info', f'Створив: {creator}'))

    if order.isMerged:
        lines.append(('info', "Об'єднане замовлення"))

    if order.for_preorder_id:
        preorder = order.for_preorder
        preorder_text = f'Передзамовлення: №{preorder.id}'
        if preorder.comment:
            preorder_text += f' ({preorder.comment})'
        lines.append(('info', preorder_text))

    related_preorders = list(order.related_preorders.all())
    if related_preorders:
        related_ids = ', '.join(f'№{preorder.id}' for preorder in related_preorders)
        lines.append(('info', f"Пов'язані передзамовлення: {related_ids}"))

    if order.isComplete:
        status = 'Статус: виконано'
        if order.dateSent:
            status += f' ({order.dateSent.strftime("%d.%m.%Y")})'
        lines.append(('info', status))
        sender = _order_detail_xls_user_name(order.userSent)
        if sender:
            lines.append(('info', f'Відправив: {sender}'))
    else:
        lines.append(('info', 'Статус: в очікуванні'))
        if order.dateToSend:
            lines.append(('info', f'Дата відправки: {order.dateToSend.strftime("%d.%m.%Y")}'))

    if order.comment:
        lines.append(('info', f'Коментар: {order.comment}'))

    np_created = list(order.npdeliverycreateddetailinfo_set.all())
    np_status = list(order.statusnpparselfromdoucmentid_set.all())
    if np_created or np_status:
        lines.append(('blank', ''))

    for delivery in np_created:
        lines.append(('np', f'Номер накладної НП: {delivery.document_id}'))
        if delivery.recipient_address:
            lines.append(('np', f'Адреса отримувача: {delivery.recipient_address}'))
        if delivery.recipient_worker:
            lines.append(('np', f'Контактна особа-отримувач: {delivery.recipient_worker}'))
        if delivery.estimated_time_delivery:
            lines.append(('np', f'Розрахункова дата доставки: {delivery.estimated_time_delivery}'))
        if delivery.cost_on_site is not None:
            lines.append(('np', f'Вартість доставки: {delivery.cost_on_site} грн.'))

    for index, document in enumerate(np_status):
        if index > 0:
            lines.append(('blank', ''))
        lines.append(('np', f'Накладна НП №{document.docNumber} — {document.status_desc}'))
        recipient = ', '.join(filter(None, [
            document.counterpartyRecipientDescription,
            document.recipientAddress,
            document.recipientFullNameEW,
        ]))
        if recipient:
            lines.append(('np', f'Отримувач: {recipient}'))
        if document.phoneRecipient:
            lines.append(('np', f'Тел.: {document.phoneRecipient}'))
        if document.warehouseSender:
            lines.append(('np', f'Відправник: {document.warehouseSender}'))
        delivery_dates = ', '.join(filter(None, [
            f'план: {document.scheduledDeliveryDate}' if document.scheduledDeliveryDate else None,
            f'факт: {document.actualDeliveryDate}' if document.actualDeliveryDate else None,
            f'отримано: {document.recipientDateTime}' if document.recipientDateTime else None,
        ]))
        if delivery_dates:
            lines.append(('np', f'Дати доставки: {delivery_dates}'))
        weight = ', '.join(filter(None, [
            f"об'ємна {document.documentWeight}" if document.documentWeight else None,
            f'фактична {document.factualWeight}' if document.factualWeight else None,
        ]))
        if weight:
            lines.append(('np', f'Вага: {weight}'))
        cost_parts = []
        if document.documentCost:
            cost_parts.append(f'{document.documentCost} грн.')
        if document.paymentMethod:
            cost_parts.append(f'оплата: {document.paymentMethod}')
        if document.payerType:
            cost_parts.append(f'платник: {document.payerType}')
        if cost_parts:
            lines.append(('np', 'Вартість доставки: ' + ', '.join(cost_parts)))
        if document.seatsAmount:
            lines.append(('np', f'Кількість місць: {document.seatsAmount}'))
        if document.announcedPrice:
            lines.append(('np', f'Оціночна вартість: {document.announcedPrice} грн.'))
        if document.cargoDescriptionString:
            lines.append(('np', f'Опис: {document.cargoDescriptionString}'))

    return lines


@team_only
def import_general_supplies_from_excel(request):
    if request.method == 'POST':
        if 'excel_file' in request.FILES:
            try:
                excel_file = request.FILES['excel_file']
                # Get column mappings from form
                name_col = int(request.POST.get('name_column', 0))
                ref_col = request.POST.get('ref_column') or None
                smn_code_col = request.POST.get('smn_code_column') or None
                package_tests_col = request.POST.get('package_tests_column')
                category_id = request.POST.get('category')
                
                # Read excel file
                import pandas as pd
                df = pd.read_excel(excel_file, header=None)  # Add header=None to read first row as data
                
                success_count = 0
                update_count = 0
                error_count = 0
                error_messages = []
                
                # Get the selected category
                category = Category.objects.get(id=category_id)
                
                for index, row in df.iterrows():
                    try:
                        # Prepare data dictionary with required fields
                        supply_data = {
                            'name': row[name_col],
                            'category': category
                        }
                        
                        # Add optional fields only if they exist and are not empty
                        if ref_col and ref_col.strip() != '':
                            ref_col_num = int(ref_col)
                            if pd.notna(row[ref_col_num]):
                                supply_data['ref'] = str(row[ref_col_num])
                            
                        if smn_code_col and smn_code_col.strip() != '':
                            smn_code_col_num = int(smn_code_col)
                            if pd.notna(row[smn_code_col_num]):
                                supply_data['SMN_code'] = str(row[smn_code_col_num])
                            
                        if package_tests_col and package_tests_col.strip() != '':
                            package_tests_col_num = int(package_tests_col)
                            if pd.notna(row[package_tests_col_num]):
                                supply_data['package_and_tests'] = str(row[package_tests_col_num])
                        
                        # Check if GeneralSupply with this name exists
                        existing_supply = GeneralSupply.objects.filter(name=row[name_col], category=category).first()
                        
                        if existing_supply:
                            # Update existing supply
                            for key, value in supply_data.items():
                                setattr(existing_supply, key, value)
                            existing_supply.save()
                            update_count += 1
                        else:
                            # Create new supply
                            general_supply = GeneralSupply(**supply_data)
                            general_supply.save()
                            success_count += 1
                        
                    except Exception as e:
                        error_count += 1
                        error_messages.append(f"Row {index + 1}: {str(e)}")
                        print(f"Error on row {index}: {str(e)}")
                        continue

                if success_count > 0 or update_count > 0:
                    message = []
                    if success_count > 0:
                        message.append(f'Created {success_count} new items')
                    if update_count > 0:
                        message.append(f'Updated {update_count} existing items')
                    messages.success(request, ' | '.join(message))
                if error_count > 0:
                    messages.warning(request, f'Failed to process {error_count} items. Check the console for details.')
                return redirect('import_general_supplies_from_excel')
                
            except Exception as e:
                messages.error(request, f'Error processing file: {str(e)}')
                return redirect('import_general_supplies_from_excel')
    
    # Get all categories for the dropdown
    categories = Category.objects.all().order_by('name')
    
    return render(request, 'supplies/supplies/import_general_supplies.html', {
        'title': 'Import General Supplies',
        'categories': categories
    })
    
    
@login_required(login_url='login')
@transaction.atomic
def import_new_preorder_from_excel(request):
    isClient = request.user.isClient() and not request.user.is_staff
    cities = City.objects.all()
    place = None
    title = 'Імпорт нових передзамовлень'
    if isClient:
        place = Place.objects.get(user=request.user)
        title = f'Імпорт нових передзамовлень для {place.get_place_name()}'
    
    
    if request.method == 'POST':
        if 'excel_file' in request.FILES:
            try:
                excel_file = request.FILES['excel_file']
                ref_col = request.POST.get('ref_column') or None
                smn_code_col = request.POST.get('smn_code_column') or None
                count_col = request.POST.get('count_column')
                print("ref_col: ", ref_col)
                print("smn_code_col: ", smn_code_col)
                print("count_col: ", count_col)
                if ref_col:
                    ref_col = int(ref_col.strip()) - 1
                    print("ref_col: ", ref_col)
                if smn_code_col:
                    smn_code_col = int(smn_code_col.strip()) - 1
                    print("smn_code_col: ", smn_code_col)
                if count_col:
                    count_col = int(count_col.strip()) - 1
                    print("count_col: ", count_col)
                # Read excel file
                import pandas as pd
                df = pd.read_excel(excel_file, header=None) 
                
                success_count = 0
                update_count = 0
                error_count = 0
                error_messages = []
                failed_rows = []
                message = []
                if not isClient:
                    place_id = request.POST.get('place_id')
                    place = Place.objects.get(id=place_id)
                dateSent = timezone.now().date()
                sups_dict = {}
                
                for index, row in df.iterrows():
                    ref = None
                    smn_code = None
                    if ref_col is not None:
                        ref = str(row[ref_col]).strip()
                    if smn_code_col is not None:
                        smn_code = str(row[smn_code_col]).strip().split('.')[0] if pd.notna(row[smn_code_col]) else None
                        
                    try:
                        general_supply = None
                        print("ref: ", ref)
                        print("smn_code: ", smn_code)
                        if ref and smn_code:
                            print("---1---")
                            try:
                                general_supply = GeneralSupply.objects.get(
                                    ref=ref,
                                    SMN_code=smn_code
                                )
                                print("---1exists---")
                            except GeneralSupply.DoesNotExist:
                                pass
                        
                        if ref and not general_supply:
                            print("---2---")
                            try:
                                general_supply = GeneralSupply.objects.get(ref=ref)
                                print("---2exists---")
                            except GeneralSupply.DoesNotExist:
                                pass
                                
                        # If not found by ref, try SMN_code
                        if smn_code and not general_supply:
                            print("---3---")
                            try:
                                general_supply = GeneralSupply.objects.get(SMN_code=smn_code)
                                print("---3exists---")
                            except GeneralSupply.DoesNotExist:
                                pass
                              
                        if not general_supply:
                            error_count += 1
                            error_messages.append(f"Row {index + 1}: Could not find GeneralSupply with provided ref, SMN_code, or name")
                            failed_rows.append({
                                    'row': index + 1,  # Excel rows start at 1, and we have header
                                    'ref': ref,
                                    'smn_code': smn_code,
                                    'reason': 'Товар не знайдено'
                                })
                            continue
                        else:
                            count_in_order_row = row[count_col]
                            try:
                                # First try to clean the string and extract only digits
                                if isinstance(count_in_order_row, str):
                                    # Remove any non-digit characters except decimal point
                                    cleaned_str = ''.join(c for c in count_in_order_row if c.isdigit() or c == '.')
                                    if cleaned_str:
                                        count_in_order_row = int(float(cleaned_str))
                                    else:
                                        raise ValueError("No valid number found")
                                elif isinstance(count_in_order_row, (int, float)):
                                    count_in_order_row = int(float(count_in_order_row))
                                else:
                                    raise ValueError("Invalid data type")
                                
                                if count_in_order_row <= 0:
                                    raise ValueError("Count must be positive")
                                    
                                if sups_dict.get(general_supply):
                                    sups_dict[general_supply] += count_in_order_row
                                else:
                                    sups_dict[general_supply] = count_in_order_row
                                    
                            except (ValueError, TypeError) as e:
                                error_count += 1
                                error_messages.append(f"Row {index + 1}: Неможливо визначити кількість")
                                failed_rows.append({
                                    'row': index + 1,
                                    'ref': ref,
                                    'smn_code': smn_code,
                                    'reason': f'Неможливо визначити кількість! Error: {str(e)}'
                                })
                            

                    except Exception as e:
                        print("--4--")
                        print(e)
                        error_count += 1
                        error_messages.append(f"Row {index + 1}: {str(e)}")
                        failed_rows.append({
                                    'row': index + 1,  # Excel rows start at 1, and we have header
                                    'ref': ref,
                                    'smn_code': smn_code,
                                    'reason': 'Помилка при імпорті. Error: ' + str(e)
                                })
                        continue
                if len(sups_dict) > 0:
                    preorder = PreOrder(userCreated=request.user, place=place, dateSent=dateSent,
                                    isComplete=True, isPreorder=True, state_of_delivery='accepted_by_customer')
                    preorder.save()    
                    message.append(f'Створено передзамовлення №{preorder.id} для {place.get_place_name()}')
                    for general_supply, count_in_order in sups_dict.items():
                        supply_in_preorder = SupplyInPreorder(
                                    generalSupply=general_supply,
                                    count_in_order=count_in_order,
                                    supply_for_order=preorder
                                )
                        success_count += 1 
                        supply_in_preorder.save()
                else:
                    message.append(f'Не вдалося створити передзамовлення для {place.get_place_name()} тому що не було знайдено жодного товару')

                if success_count > 0 or update_count > 0:
                    
                    if success_count > 0:
                        message.append(f'Додано успішно {success_count} позицій')
                    messages.success(request, '\n'.join(message))
                if error_count > 0:
                    error_details = "\n".join([
                        f"Row {row['row']}: Ref: {row['ref']}, SMN: {row['smn_code']} - {row['reason']}"
                        for row in failed_rows
                    ])
                    messages.warning(
                        request,
                        f'Не вдалося обробити {error_count} позицій:\n{error_details}'
                    )
                return redirect('import_new_preorder_from_excel')
                
            except Exception as e:
                error_message = f'Помилка при імпорті: {str(e)}'
                if isinstance(e, (ValueError, TypeError)):
                    error_message = f'Помилка при обробці даних: {str(e)}'
                elif isinstance(e, FileNotFoundError):
                    error_message = 'Файл не знайдено'
                elif isinstance(e, pd.errors.EmptyDataError):
                    error_message = 'Excel файл порожній'
                elif isinstance(e, pd.errors.ParserError):
                    error_message = 'Помилка при читанні Excel файлу. Перевірте формат файлу'
                print(f"Debug - Exception type: {type(e)}, Message: {str(e)}")  # Add debug logging
                messages.error(request, error_message)
                return redirect('import_new_preorder_from_excel')
            
    return render(request, 'supplies/supplies/import_new_preorder.html', {
        'title': title,
        'cities': cities,
        'isClient': isClient
    })
@client_sees_only_own(Place, 'place_id')
def analytics_report_to_xls(request, place_id):
    place = get_object_or_404(Place, id=place_id)
    analytics = PreorderAnalytics(place)
    report = analytics.get_analytics_report()
    
    place_name = ', '.join(filter(None, [place.name, _order_detail_xls_place_city(place)]))
    title = ('title', f'Аналітика передзамовлень: {place_name}')
    out = Report(f'Аналітика передзамовлень {place_name}')
    summary = out.sheet('Загальна статистика')
    widths = [45, 25]
    for col, width in enumerate(widths):
        summary.set_column(col, col, width)
    top = out.heading(summary, [title], widths)
    for row, (label, value, num_format) in enumerate((
            ('Всього передзамовлень', report['total_orders'], '#,##0'),
            ('Останнє передзамовлення', report['last_order_date'], DATE),
            ('Середня частота, днів', report['order_frequency'] or 0, '0'),
            ('Очікувана дата наступного передзамовлення', report['next_predicted_order'], DATE)), start=top):
        summary.write(row, 0, label, out.cell())
        summary.write(row, 1, value if value is not None else '', out.cell(num_format=num_format))
    out.add_table('Рекомендовані товари', [title, ('info', 'Рекомендовані товари')], [
        NAME, PACKAGE, CATEGORY, ('Рекомендована кількість', 16, '#,##0'), ('Середня кількість', 13, '#,##0'),
        ('Загальна кількість', 13, '#,##0'), ('Кількість замовлень', 13, '#,##0'),
    ], [[
        *product_cells(item['product'])[:3], item['suggested_quantity'], int(item['avg_quantity']),
        item['total_quantity'], item['total_orders'],
    ] for item in report['suggestions']])
    return out.finish()


@login_required
@allowed_users(allowed_roles=['admin', 'empl'])
def preorder_items_table_to_xls(request, place_id):
    """
    Export preorder items to Excel in Ukrainian language
    """
    return _preorder_items_table_to_xls(request, place_id, language='uk')

@login_required
@allowed_users(allowed_roles=['admin', 'empl'])
def preorder_items_table_to_xls_en(request, place_id):
    """
    Export preorder items to Excel in English language
    """
    return _preorder_items_table_to_xls(request, place_id, language='en')

def _preorder_items_table_to_xls(request, place_id, language='uk'):
    """Усі товари, які організація будь-коли замовляла в передзамовленнях."""
    place = get_object_or_404(Place.objects.select_related('city_ref'), id=place_id)
    items = SupplyInPreorder.objects.filter(supply_for_order__place=place).values(
        'generalSupply', 'generalSupply__name', 'generalSupply__ref', 'generalSupply__SMN_code',
        'generalSupply__package_and_tests', 'generalSupply__category__name',
    ).annotate(
        total_quantity=Sum('count_in_order'), avg_quantity=Avg('count_in_order'),
        order_count=Count('supply_for_order', distinct=True), last_order_date=Max('supply_for_order__dateCreated'),
    ).order_by('-total_quantity')

    city, address = _order_detail_xls_place_city(place), place.address or ''
    if language == 'en':
        name = place.get_place_name_en()
        try:
            translator = Translator()
            city = translator.translate(city, src='uk', dest='en').text if city else ''
            address = translator.translate(address, src='uk', dest='en').text if address else ''
        except Exception:
            pass   # без перекладу лишаються українські назви
        filename, sheet_name, title = f'Preorder Items {name}', 'Preorder Items', f'Preorder Items for: {name}'
        labels = ('City', 'Address', 'Type')
        kind = 'Private Organization' if place.isPrivatePlace else 'Public Organization'
        headers = ('Item Name', 'REF', 'SMN Code', 'Package/Tests', 'Category', 'Total Quantity', 'Average Quantity',
                   'Number of Orders', 'Last Order Date')
    else:
        filename, sheet_name = f'Товари передзамовлень {place.name}', 'Товари передзамовлень'
        title = f'Товари передзамовлень: {place.name}'
        labels = ('Місто', 'Адреса', 'Тип')
        kind = 'Приватна організація' if place.isPrivatePlace else 'Державна організація'
        headers = ('Назва товару', 'REF', 'SMN Code', 'Пакування / Тести', 'Категорія', 'Загальна кількість',
                   'Середня кількість', 'Кількість замовлень', 'Останнє замовлення')
    widths = (42, 18, 18, 20, 18, 13, 13, 13, 14)
    formats = (None,) * 5 + ('#,##0', '#,##0.##', '#,##0', DATE)
    report = Report(filename)
    report.add_table(
        sheet_name,
        [('title', title), *(('info', f'{label}: {value}') for label, value in zip(labels, (city, address, kind)) if value)],
        [column if column[2] else column[:2] for column in zip(headers, widths, formats)],
        [[item['generalSupply__name'], item['generalSupply__ref'], item['generalSupply__SMN_code'],
          item['generalSupply__package_and_tests'], item['generalSupply__category__name'], item['total_quantity'],
          round(item['avg_quantity'] or 0, 2), item['order_count'], item['last_order_date']] for item in items])
    return report.finish()

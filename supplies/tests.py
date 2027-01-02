import datetime
import json
from collections import Counter
from io import BytesIO
from unittest.mock import Mock, patch
from zipfile import ZipFile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.db.models import F
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import load_workbook

from . import NPViews, views
from .models import (
    BookedOrderInCart, BookedSupplyInOrderInCart, City, DeliveryOrder, DeliverySupplyInCart, Device, GeneralDevice, GeneralSupply, NPDeliveryCreatedDetailInfo, Order, OrderInCart,
    Place, PreOrder, PreorderInCart, StatusNPParselFromDoucmentID, Supply, SupplyInBookedOrder, SupplyInOrder,
    SupplyInOrderInCart, SupplyInPreorder, SupplyInPreorderInCart,
)
from .generate_order import build_rows
from .order_merge import merge_orders


web_settings = override_settings(
    STATICFILES_STORAGE='django.contrib.staticfiles.storage.StaticFilesStorage',
    MIDDLEWARE=[m for m in settings.MIDDLEWARE if 'debug_toolbar' not in m],
    SECURE_SSL_REDIRECT=False,
)


@web_settings
class MarkingPrintTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='worker', password='x')
        self.user.groups.add(Group.objects.get_or_create(name='empl')[0])
        self.client.force_login(self.user)
        self.docs = [NPDeliveryCreatedDetailInfo.objects.create(
            document_id=f'2045000000000{i}', ref=f'ref-{i}', cost_on_site=1, estimated_time_delivery='01.01.2027')
            for i in (1, 2)]
        for document, seats in zip(self.docs, '28'):
            StatusNPParselFromDoucmentID.objects.create(
                docNumber=document.document_id, status_code='1', status_desc='', seatsAmount=seats)
        self.url = reverse('np_marking_print')
        self.ids = ','.join(str(d.pk) for d in self.docs)

    def test_picker_offers_six_cells_without_calling_np(self):
        with patch('supplies.np_waybills.requests.post') as post:
            response = self.client.get(self.url, {'docs': self.ids})
        post.assert_not_called()
        for position in range(1, 7):
            self.assertContains(response, f'docs={self.ids}&amp;position={position}"')

    def test_modal_previews_first_sheet(self):
        response = self.client.get(self.url, {'docs': self.ids, 'modal': '1'})
        self.assertNotContains(response, '<html')
        self.assertEqual(response.context['label_count'], 10)
        self.assertEqual([label['seat'] for label in json.loads(response.context['labels'])],
                         ['1/2', '2/2', '1/8', '2/8', '3/8', '4/8'])

    def test_seats_of_new_waybill_come_from_np(self):
        StatusNPParselFromDoucmentID.objects.all().delete()
        row = {'Number': self.docs[0].document_id, 'SeatsAmount': '3'}
        with patch('supplies.np_waybills.np_call', return_value=([row], '')):
            response = self.client.get(self.url, {'docs': self.ids, 'modal': '1'})
        self.assertEqual((response.context['label_count'], response.context['exact']), (4, False))

    def test_pdf_starts_from_chosen_cell(self):
        with patch('supplies.np_waybills.requests.post', return_value=Mock(content=b'%PDF-1.4')) as post:
            response = self.client.get(self.url, {'docs': self.ids, 'position': '3'})
        self.assertEqual(response['Content-Type'], 'application/pdf')
        sent = post.call_args.kwargs['json']['methodProperties']
        self.assertEqual((sent['Position'], sent['DocumentRefs']), (3, ['ref-1', 'ref-2']))

    def test_np_error_is_shown(self):
        answer = Mock(content=b'{}', status_code=200, json=lambda: {'errors': ['Document not found']})
        with patch('supplies.np_waybills.requests.post', return_value=answer):
            response = self.client.get(self.url, {'docs': self.ids, 'position': '1'})
        self.assertContains(response, 'Document not found', status_code=502)

    def test_bad_parameters(self):
        for params in ({}, {'docs': 'abc'}, {'docs': '999999999'}, {'docs': self.ids, 'position': '7'}):
            with self.subTest(params):
                self.assertEqual(self.client.get(self.url, params).status_code, 404)

    def test_client_has_no_access(self):
        with patch.object(get_user_model(), 'isClient', return_value=True):
            self.assertEqual(self.client.get(self.url, {'docs': self.ids}).status_code, 404)


@web_settings
class MergeOrdersTests(TestCase):
    def setUp(self):
        push = patch.object(views, 'sendPushMsgCart')
        push.start()
        self.addCleanup(push.stop)
        users = get_user_model().objects
        self.boss = users.create_user('boss', password='x', is_staff=True)
        for name in ('admin', 'empl'):
            self.boss.groups.add(Group.objects.get_or_create(name=name)[0])
        self.customer = users.create_user('customer', password='x')
        self.customer.groups.add(Group.objects.get_or_create(name='client')[0])
        self.place = Place.objects.create(name='Клініка')
        self.place.user.add(self.customer)
        self.general = GeneralSupply.objects.create(name='Тест A')
        self.lot1, self.lot2, self.lot3 = (Supply.objects.create(
            name='Тест', general_supply=self.general, supplyLot=lot, count=100, countOnHold=0,
            expiredDate=datetime.date(2028, 1, 1)) for lot in ('L1', 'L2', 'L3'))

    def order(self, *lines, **fields):
        """lines: (партія, кількість[, рядок передзамовлення[, бронь]])"""
        order = Order.objects.create(**{'place': self.place, 'userCreated': self.boss, **fields})
        for supply, count, *links in lines:
            preorder_line, booked = (links + [None, None])[:2]
            SupplyInOrder.objects.create(
                supply_for_order=order, supply=supply, generalSupply=self.general, count_in_order=count,
                lot=supply.supplyLot, date_expired=supply.expiredDate,
                supply_in_preorder=preorder_line, supply_in_booked_order=booked)
            source = booked or supply
            source.refresh_from_db()
            source.countOnHold += count
            source.save()
        return order

    def waybill(self, order, code):
        number = f'n{order.pk}'
        NPDeliveryCreatedDetailInfo.objects.create(
            document_id=number, ref=number, cost_on_site=1, estimated_time_delivery='-', for_order=order, userCreated=self.boss)
        StatusNPParselFromDoucmentID.objects.create(docNumber=number, status_code=code, status_desc='', for_order=order)

    def merge(self, *orders):
        return merge_orders([order.pk for order in orders], self.boss)

    def lots(self, order):
        return sorted(order.supplyinorder_set.values_list('lot', 'count_in_order'))

    def mixed_orders(self):
        """Склад, бронь і два передзамовлення впереміш."""
        pre1, pre2 = (PreOrder.objects.create(place=self.place, isComplete=True, state_of_delivery='Awaiting') for _ in 'ab')
        line1, line2 = (SupplyInPreorder.objects.create(
            supply_for_order=p, generalSupply=self.general, count_in_order=10) for p in (pre1, pre2))
        booked = SupplyInBookedOrder.objects.create(
            supply=self.lot1, generalSupply=self.general, supply_for_place=self.place, supply_in_preorder=line1, count_in_order=8)
        free = SupplyInBookedOrder.objects.create(
            supply=self.lot3, generalSupply=self.general, supply_for_place=self.place, count_in_order=6)
        Supply.objects.filter(pk=self.lot1.pk).update(countOnHold=8)
        Supply.objects.filter(pk=self.lot3.pk).update(countOnHold=6)
        first = self.order((self.lot1, 2), (self.lot1, 1, line1), (self.lot1, 3, line1, booked), (self.lot3, 1, None, free),
                           for_preorder=pre1, dateToSend=datetime.date(2027, 2, 5))
        second = self.order((self.lot1, 3), (self.lot1, 5, line1), (self.lot1, 2, line2), dateToSend=datetime.date(2027, 2, 1))
        second.related_preorders.add(pre1, pre2)
        third = self.order((self.lot2, 4), (self.lot1, 2, line1, booked), (self.lot3, 2, None, free), (self.lot3, 7))
        return [first, second, third]

    def state(self):
        return [list(rows) for rows in (
            Supply.objects.order_by('pk').values_list('count', 'countOnHold'),
            SupplyInBookedOrder.objects.order_by('pk').values_list('count_in_order', 'countOnHold'),
            SupplyInPreorder.objects.order_by('pk').values_list('count_in_order_current', 'state_of_delivery'),
            PreOrder.objects.order_by('pk').values_list('state_of_delivery'))]

    def totals(self):
        totals = Counter()
        for *key, count in SupplyInOrder.objects.values_list(
                'supply', 'supply_in_preorder', 'supply_in_booked_order', 'count_in_order'):
            totals[tuple(key)] += count
        return totals

    def test_lines_and_holds_are_kept(self):
        orders = self.mixed_orders()
        totals, state = self.totals(), self.state()
        (merged,), skipped = self.merge(*orders)
        self.assertEqual((self.totals(), self.state(), skipped), (totals, state, []))
        self.assertEqual(merged.supplyinorder_set.count(), len(totals))
        self.assertEqual(merged.related_preorders.count(), 2)
        self.assertEqual(merged.dateToSend, datetime.date(2027, 2, 1))
        self.assertEqual(Order.objects.get(), merged)

    def test_sending_merged_equals_sending_separately(self):
        orders = self.mixed_orders()
        savepoint = transaction.savepoint()
        for order in orders:
            views.update_order_status_core(order.pk, self.boss)
        separately = self.state()
        transaction.savepoint_rollback(savepoint)
        (merged,), _ = self.merge(*orders)
        views.update_order_status_core(merged.pk, self.boss)
        self.assertEqual(self.state(), separately)

    def test_sent_order_is_not_reopened(self):
        sent, *rest = self.order((self.lot1, 10)), self.order((self.lot1, 5)), self.order((self.lot1, 1))
        views.update_order_status_core(sent.pk, self.boss)
        (merged,), skipped = self.merge(sent, *rest)
        self.assertEqual(self.lots(merged), [('L1', 6)])
        self.assertIn(f'№{sent.pk}', skipped[0])
        self.assertTrue(Order.objects.filter(pk=sent.pk, isComplete=True).exists())

    def test_repeated_merge_does_nothing(self):
        orders = [self.order((self.lot1, 10)), self.order((self.lot1, 5))]
        self.merge(*orders)
        self.assertEqual(self.merge(*orders)[0], [])
        self.assertEqual(SupplyInOrder.objects.get().count_in_order, 15)

    def test_merged_away_order_cannot_be_sent(self):
        orders = [self.order((self.lot1, 10)), self.order((self.lot1, 5))]
        stale = Order.objects.get(pk=orders[0].pk)
        self.merge(*orders)
        with self.assertRaises(ValueError):
            views.update_order_status_core(stale, self.boss)
        self.lot1.refresh_from_db()
        self.assertEqual((self.lot1.count, self.lot1.countOnHold, Order.objects.count()), (100, 15, 1))

    def test_handed_over_parcel_stays_separate(self):
        sent, a, b = self.order((self.lot1, 1)), self.order((self.lot2, 2)), self.order((self.lot2, 3))
        self.waybill(sent, '5')
        self.waybill(a, '1')
        (merged,), skipped = self.merge(sent, a, b)
        self.assertEqual(self.lots(merged), [('L2', 5)])
        self.assertIn('прийняла Нова Пошта', skipped[0])
        self.assertEqual([w.status_code for w in merged.waybills()], ['1'])
        with patch.object(NPViews, 'get_np_delivery_details'), patch.object(NPViews.time, 'sleep'):
            NPViews.complete_all_orders_with_np_status_code()
        merged.refresh_from_db()
        sent.refresh_from_db()
        self.assertEqual((sent.isComplete, merged.isComplete), (True, False))

    def test_lines_of_deleted_lots_are_kept(self):
        line = SupplyInPreorder.objects.create(
            supply_for_order=PreOrder.objects.create(place=self.place), generalSupply=self.general, count_in_order=9)
        orders = [self.order((self.lot1, 1, line), (self.lot3, 4)), self.order((self.lot2, 2, line), (self.lot3, 5))]
        Supply.objects.all().delete()
        (merged,), _ = self.merge(*orders)
        self.assertEqual(self.lots(merged), [('L1', 1), ('L2', 2), ('L3', 9)])

    def test_long_comments_are_explained(self):
        orders = [self.order(comment='к' * 200), self.order(comment='к' * 200)]
        merged, skipped = self.merge(*orders)
        self.assertEqual((merged, Order.objects.count()), ([], 2))
        self.assertIn('коментарі', skipped[0])

    def test_failure_changes_nothing(self):
        orders = [self.order((self.lot1, 1)), self.order((self.lot1, 1))]
        self.waybill(orders[0], '1')
        with patch('supplies.order_merge.SupplyInOrder.objects.bulk_create', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.merge(*orders)
        self.assertEqual(Order.objects.count(), 2)
        self.assertEqual(len(orders[0].waybills()), 1)

    def test_orders_without_place_and_other_places(self):
        other = Place.objects.create(name='Інша')
        orders = [self.order(place=None), self.order(place=None), self.order(), self.order(place=other)]
        merged, skipped = self.merge(*orders)
        self.assertEqual((merged, Order.objects.count()), ([], 4))
        self.assertIn('не вказано організацію', skipped[0])

    def test_pin_and_author(self):
        (merged,), _ = self.merge(self.order(isPinned=True, userCreated=self.customer), self.order(userCreated=self.customer))
        self.assertEqual((merged.isPinned, merged.userCreated), (True, self.customer))
        (merged,), _ = self.merge(merged, self.order())
        self.assertEqual(merged.userCreated, self.boss)

    def test_buttons(self):
        orders = [self.order((self.lot1, 1)), self.order((self.lot1, 2))]
        data = {'merge_choosed': '1', 'register_exls_selected_buttons': [order.pk for order in orders]}
        self.client.force_login(self.customer)
        self.assertEqual(self.client.post('/orders', data).status_code, 403)
        self.assertEqual(Order.objects.count(), 2)
        self.client.force_login(self.boss)
        self.assertEqual(self.client.post('/orders', data).json()['status'], 'success')
        self.order((self.lot1, 4))
        answer = self.client.post('/orders', {'merge_all_orders_for_the_same_place': '1'}).json()
        self.assertEqual(answer['merged_order_ids'], [Order.objects.get().pk])
        self.assertEqual(SupplyInOrder.objects.get().count_in_order, 7)
        self.assertEqual(self.client.post('/orders', data).json()['status'], 'warning')

    def test_buttons_are_shown_only_when_useful(self):
        other = Place.objects.create(name='Інша')
        a, b, foreign, sent, handed = (
            self.order(), self.order(), self.order(place=other), self.order(place=other, isComplete=True),
            self.order(place=other))
        self.waybill(handed, '5')
        no_place = [self.order(place=None), self.order(place=None)]
        self.client.force_login(self.boss)

        def selected(*orders):
            page = self.client.post(reverse('register_exls_selected_buttons'),
                                    {'register_exls_selected_buttons': [order.pk for order in orders]})
            return 'name="merge_choosed"' in page.content.decode()

        for orders, shown in (((), False), ((a,), False), ((a, foreign), False), ((foreign, sent), False),
                              ((foreign, handed), False), (no_place, False), ((a, b), True), ((a, b, foreign), True)):
            with self.subTest(orders=orders):
                self.assertEqual(selected(*orders), shown)

        Order.objects.filter(pk__in=[order.pk for order in no_place]).delete()
        merge_all = 'name="merge_all_orders_for_the_same_place"'
        self.assertIn(merge_all, self.client.get('/orders').content.decode())
        b.delete()
        self.assertNotIn(merge_all, self.client.get('/orders').content.decode())


@web_settings
class SendSelectedTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.boss = users.create_user('boss', password='x', is_staff=True)
        self.worker = users.create_user('worker', password='x')
        self.worker.groups.add(Group.objects.get_or_create(name='empl')[0])
        self.place = Place.objects.create(name='Клініка')
        self.supply = Supply.objects.create(
            name='Тест', general_supply=GeneralSupply.objects.create(name='Тест'), supplyLot='L', count=10, countOnHold=5,
            expiredDate=datetime.date(2028, 1, 1))
        self.orders = [self.order(2), self.order(3)]
        self.client.force_login(self.boss)

    def order(self, count):
        order = Order.objects.create(place=self.place, userCreated=self.boss)
        SupplyInOrder.objects.create(
            supply_for_order=order, supply=self.supply, generalSupply=self.supply.general_supply, count_in_order=count)
        return order

    def waybill(self, order):
        NPDeliveryCreatedDetailInfo.objects.create(
            document_id=order.pk, ref='r', cost_on_site=1, estimated_time_delivery='-', for_order=order)

    def modal(self):
        return self.client.get(reverse('order_send_modal'), {'ids': ','.join(str(order.pk) for order in self.orders)})

    def buttons(self):
        return self.client.post(reverse('register_exls_selected_buttons'), {
            'register_exls_selected_buttons': [order.pk for order in self.orders]}).content.decode()

    def test_send(self):
        self.waybill(self.orders[0])
        page = self.modal()
        self.assertContains(page, 'Відправити: 2')
        self.assertContains(page, 'Без накладної: 1.')
        self.assertContains(page, 'протягом 3 днів')
        urls = [reverse('order_send', args=[order.pk]) for order in self.orders]
        self.assertEqual([self.client.post(url).status_code for url in urls], [200, 200])
        self.assertEqual(self.client.post(urls[0]).status_code, 409)
        self.supply.refresh_from_db()
        self.assertEqual((self.supply.count, self.supply.countOnHold), (5, 0))
        self.assertEqual(Order.objects.filter(isComplete=True, userSent=self.boss).count(), 2)
        self.assertContains(self.modal(), 'Оновіть сторінку')

    def test_buttons_and_access(self):
        self.assertIn('data-send-selected', self.buttons())
        self.assertNotIn('name="print_choosed"', self.buttons())
        self.waybill(self.orders[0])
        for action in ('name="print_choosed"', 'name="add_to_register_choosed"', 'data-delete-selected="waybills"',
                       'data-delete-selected="orders"', 'name="export_to_excel_choosed"', 'print-selected-orders-btn'):
            self.assertIn(action, self.buttons())
        self.assertContains(self.client.get('/orders'), 'id="orderSendModal"')
        self.client.force_login(self.worker)
        self.assertNotIn('data-send-selected', self.buttons())
        self.assertEqual(self.modal().status_code, 404)
        self.assertEqual(self.client.post(reverse('order_send', args=[self.orders[0].pk])).status_code, 404)


@web_settings
class OrderToBookingTests(TestCase):
    order = MergeOrdersTests.order
    waybill = MergeOrdersTests.waybill
    setUp = MergeOrdersTests.setUp

    def convert(self, order, user=None):
        self.client.force_login(user or self.boss)
        return self.client.post(reverse('convert_order_to_booked_order', args=[order.pk]))

    def booked(self, count, **fields):
        Supply.objects.filter(pk=self.lot1.pk).update(countOnHold=count)
        return SupplyInBookedOrder.objects.create(
            supply=self.lot1, generalSupply=self.general, supply_for_place=self.place, count_in_order=count, lot='L1', **fields)

    def bookings(self):
        return list(SupplyInBookedOrder.objects.order_by('pk').values_list('lot', 'count_in_order', 'countOnHold'))

    def holds(self):
        return list(Supply.objects.order_by('pk').values_list('countOnHold', flat=True))

    def refused(self, order, text, **kwargs):
        before = self.bookings(), self.holds(), Order.objects.count(), SupplyInOrder.objects.count()
        answer = self.convert(order, **kwargs)
        self.assertEqual(answer.status_code, 409)
        self.assertIn(text, answer.json()['error'])
        self.assertEqual((self.bookings(), self.holds(), Order.objects.count(), SupplyInOrder.objects.count()), before)

    def test_stock_lines_join_existing_booking(self):
        line = SupplyInPreorder.objects.create(
            supply_for_order=PreOrder.objects.create(place=self.place), generalSupply=self.general, count_in_order=9)
        self.assertEqual(self.convert(self.order((self.lot1, 5), (self.lot2, 3))).status_code, 200)
        self.assertEqual(self.convert(self.order((self.lot1, 2), (self.lot1, 4, line))).status_code, 200)
        self.assertEqual(self.bookings(), [('L1', 7, 0), ('L2', 3, 0), ('L1', 4, 0)])
        self.assertEqual(SupplyInBookedOrder.objects.last().supply_in_preorder, line)
        self.assertEqual((self.holds(), Order.objects.count()), ([11, 3, 0], 0))

    def test_line_from_booking_returns_to_it(self):
        booked = self.booked(10)
        self.convert(self.order((self.lot1, 4, None, booked)))
        self.assertEqual((self.bookings(), self.holds()), ([('L1', 10, 0)], [10, 0, 0]))

    def test_booking_and_stock_lines_of_one_lot(self):
        booked = self.booked(10)
        self.lot1.refresh_from_db()
        self.convert(self.order((self.lot1, 4, None, booked), (self.lot1, 3)))
        self.assertEqual((self.bookings(), self.holds()), ([('L1', 13, 0)], [13, 0, 0]))

    def test_refusals_change_nothing(self):
        sent = self.order((self.lot1, 5))
        views.update_order_status_core(sent.pk, self.boss)
        self.refused(sent, 'вже відправлено')
        self.refused(self.order((self.lot1, 5), place=None), 'організацію')
        self.refused(self.order(), 'немає товарів')
        broken = self.order((self.lot1, 5), (self.lot2, 3))
        self.waybill(broken, '1')
        self.lot2.delete()
        with patch('supplies.np_waybills.np_call') as call:
            self.refused(broken, 'LOT L2')
            call.assert_not_called()
        self.assertEqual(len(broken.waybills()), 1)

    def test_waybills(self):
        order = self.order((self.lot1, 5))
        self.waybill(order, '5')
        self.refused(order, 'накладні')
        StatusNPParselFromDoucmentID.objects.update(status_code='1')
        with patch('supplies.np_waybills.np_call', return_value=([], '')):
            self.assertEqual(self.convert(order).status_code, 200)
        self.assertEqual((self.bookings(), NPDeliveryCreatedDetailInfo.objects.count()), ([('L1', 5, 0)], 0))

    def test_failure_changes_nothing(self):
        order = self.order((self.lot1, 5), (self.lot2, 3))
        with patch.object(Order, 'delete', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.convert(order)
        self.assertEqual((self.bookings(), order.supplyinorder_set.count()), ([], 2))

    def test_access_and_method(self):
        order = self.order((self.lot1, 5))
        self.assertEqual(self.convert(order, self.customer).status_code, 404)
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse('convert_order_to_booked_order', args=[order.pk])).status_code, 405)
        self.waybill(order, '1')
        self.place.city_ref = City.objects.create(name='Київ')
        self.place.save()
        self.assertContains(self.client.get(reverse('orderDetail', args=[order.pk, 0])), f'data-waybills="№n{order.pk}"')
        self.assertEqual((self.bookings(), Order.objects.count()), ([], 1))


@web_settings
class OrderToPreorderTests(TestCase):
    order = MergeOrdersTests.order

    def setUp(self):
        MergeOrdersTests.setUp(self)
        self.other = GeneralSupply.objects.create(name='Тест B')
        self.client.force_login(self.boss)

    def preorder(self, *lines, state='Awaiting'):
        preorder = PreOrder.objects.create(place=self.place, isComplete=True, state_of_delivery=state)
        for general, count in lines:
            SupplyInPreorder.objects.create(supply_for_order=preorder, generalSupply=general, count_in_order=count)
        return preorder

    def link(self, order, preorder):
        return self.client.post(reverse('order_add_to_preorder', args=[order.pk]), {'selectedPreorder': preorder.pk})

    def delivered(self, preorder):
        preorder.refresh_from_db()
        return [preorder.state_of_delivery, *preorder.supplyinpreorder_set.order_by('pk').values_list('count_in_order_current', flat=True)]

    def test_open_order_counts_when_sent(self):
        preorder = self.preorder((self.general, 9), (self.other, 2))
        order = self.order((self.lot1, 4), (self.lot2, 5))
        self.assertEqual(self.link(order, preorder).status_code, 200)
        self.assertEqual(self.delivered(preorder), ['Awaiting', 0, 0])
        stale = Order.objects.get(pk=order.pk)
        Order.objects.filter(pk=order.pk).update(comment='новий')
        views.update_order_status_core(stale, self.boss)
        self.assertEqual(self.delivered(preorder), ['Partial', 9, 0])
        order.refresh_from_db()
        self.assertEqual((order.comment, order.for_preorder, order.isComplete), ('новий', preorder, True))

    def test_sent_order_counts_once(self):
        preorder, second = self.preorder((self.general, 4)), self.preorder((self.general, 9))
        order = self.order((self.lot1, 4))
        views.update_order_status_core(order.pk, self.boss)
        self.assertEqual(self.link(order, preorder).status_code, 200)
        for again in (preorder, second):
            answer = self.link(order, again)
            self.assertEqual(answer.status_code, 409)
            self.assertIn(f'№{preorder.pk}', answer.json()['error'])
        self.assertEqual((self.delivered(preorder), self.delivered(second)), (['Complete', 4], ['Awaiting', 0]))

    def test_nothing_in_common(self):
        foreign, empty, good = self.preorder((self.other, 9)), self.preorder(), self.preorder((self.general, 1))
        good_id, order = good.pk, self.order((self.lot1, 4))
        self.preorder((self.other, 1))
        for preorder in (foreign, empty):
            self.assertEqual(self.link(order, preorder).status_code, 409)
        page = self.client.get(reverse('order_add_to_preorder', args=[order.pk])).content.decode()
        self.assertEqual(page.count('disabled>\n'), 3)
        self.assertLess(page.index(f'value="{good_id}"'), page.index('Немає що зарахувати'))

    def test_state_is_kept_until_something_is_delivered(self):
        for state in ('accepted_by_customer', 'Awaiting'):
            preorder = self.preorder((self.other, 9), state=state)
            views.update_order_status_core(self.order((self.lot1, 1), for_preorder=preorder).pk, self.boss)
            self.assertEqual(self.delivered(preorder), [state, 0])
        empty = self.preorder()
        views.update_order_status_core(self.order((self.lot1, 1), for_preorder=empty).pk, self.boss)
        self.assertEqual(self.delivered(empty), ['Awaiting'])
        reopened = self.preorder((self.other, 9), state='Complete')
        reopened.update_order_state_of_delivery_status()
        self.assertEqual(reopened.state_of_delivery, 'Partial')

    def test_free_booking_in_open_order_is_counted(self):
        Supply.objects.filter(pk=self.lot1.pk).update(countOnHold=5)
        booked = SupplyInBookedOrder.objects.create(
            supply=self.lot1, generalSupply=self.general, supply_for_place=self.place, count_in_order=5)
        preorder = self.preorder((self.general, 9))
        self.link(self.order((self.lot1, 5, None, booked)), preorder)
        row, = build_rows(preorder)
        self.assertEqual((row['in_open_orders'], row['left'], row['booked_total']), (5, 4, 0))
        own = SupplyInBookedOrder.objects.create(
            supply=self.lot2, generalSupply=self.general, supply_for_place=self.place, count_in_order=3, supply_in_preorder=row['line'])
        self.order((self.lot2, 3, row['line'], own))
        row, = build_rows(preorder)
        self.assertEqual((row['in_open_orders'], row['left'], row['booked_total']), (5, 1, 3))

    def test_access_and_order_without_place(self):
        preorder, order = self.preorder((self.general, 9)), self.order((self.lot1, 4))
        homeless = self.order((self.lot1, 4), place=None)
        self.assertContains(self.client.get(reverse('order_add_to_preorder', args=[homeless.pk])), 'не вказано організацію')
        self.assertEqual(self.link(homeless, preorder).status_code, 409)
        self.client.force_login(self.customer)
        self.assertEqual(self.link(order, preorder).status_code, 404)
        self.assertFalse(SupplyInOrder.objects.filter(supply_in_preorder__isnull=False).exists())


@web_settings
class OrderCommentTests(TestCase):
    order = MergeOrdersTests.order

    def setUp(self):
        MergeOrdersTests.setUp(self)
        self.place.city_ref = City.objects.create(name='Київ')
        self.place.save()
        self.item = self.order((self.lot1, 1))
        self.url = reverse('order_comment', args=[self.item.pk])
        self.client.force_login(self.boss)

    def save(self, text):
        answer = self.client.post(self.url, {'comment': text})
        self.item.refresh_from_db()
        return answer.status_code

    def test_lines_are_kept_and_shown(self):
        self.assertEqual((self.save('Перший\r\n\r\n<b>другий</b>  '), self.item.comment), (200, 'Перший\n\n<b>другий</b>'))
        self.assertContains(self.client.get(self.url), 'Перший\n\n&lt;b&gt;другий&lt;/b&gt;')
        self.assertContains(self.client.get(reverse('orderDetail', args=[self.item.pk, 0])), 'Перший<br><br>&lt;b&gt;другий&lt;/b&gt;')
        self.assertEqual((self.save(' \n '), self.item.comment), (200, None))
        self.assertNotContains(self.client.get(reverse('orderDetail', args=[self.item.pk, 0])), 'class="rh-comment"')

    def test_length(self):
        self.assertEqual(self.save('я\r\n' * 150), 200)   # 300 символів: перенос рахується за один
        self.assertEqual(self.save('я' * 301), 400)
        self.assertEqual(len(self.item.comment), 299)

    def test_client_edits_only_own(self):
        self.client.force_login(self.customer)
        self.assertEqual(self.save('моє'), 200)
        self.place.user.clear()
        self.assertEqual((self.save('чуже'), self.item.comment), (404, 'моє'))

    def test_excel_row_fits_all_lines(self):
        self.save('\n'.join('абвгд'))
        book = load_workbook(BytesIO(self.client.get(reverse('orderDetailCsv', args=[self.item.pk])).content))
        row, = [cell.row for (cell, *_) in book.active.iter_rows() if str(cell.value).startswith('Коментар:')]
        self.assertGreaterEqual(book.active.row_dimensions[row].height, 90)


@web_settings
class CartCommentTests(TestCase):
    """Коментар у кілька рядків з кошиків замовлення, передзамовлення, броні та зі сторінки передзамовлення."""
    order = MergeOrdersTests.order
    TYPED, SAVED = 'Перший\r\n\r\n<b>другий</b>', 'Перший\n\n<b>другий</b>'

    def setUp(self):
        MergeOrdersTests.setUp(self)
        push = patch.object(views, 'sendPushMsgPreorder')
        push.start()
        self.addCleanup(push.stop)
        self.place.city_ref = City.objects.create(name='Київ')
        self.place.save()
        self.client.force_login(self.boss)

    def order_cart(self):
        cart = OrderInCart.objects.create(userCreated=self.boss)
        item = SupplyInOrderInCart.objects.create(supply=self.lot1, supply_for_order=cart, count_in_order=1)
        return reverse('cart'), {'place_id': self.place.pk, f'count_{item.pk}': 1, 'save': ''}

    def preorder_cart(self):
        cart = PreorderInCart.objects.create(userCreated=self.boss)
        item = SupplyInPreorderInCart.objects.create(general_supply=self.general, supply_for_order=cart, count_in_order=1)
        return reverse('precart'), {'place_id': self.place.pk, f'count_{item.pk}': 1, 'isComplete': 'on', 'save': ''}

    def booked_cart(self):
        booked = SupplyInBookedOrder.objects.create(
            supply=self.lot1, generalSupply=self.general, supply_for_place=self.place, count_in_order=1)
        cart = BookedOrderInCart.objects.create(userCreated=self.boss, place=self.place)
        item = BookedSupplyInOrderInCart.objects.create(supply=booked, supply_for_order=cart, count_in_order=1)
        return reverse('booked_cart_details', args=[cart.pk]), {f'count_{item.pk}': 1, 'save': ''}

    def post(self, cart, **data):
        with patch('supplies.booked_flow.booked_view.sendPushMsgCart'):
            return self.client.post(cart[0], {**cart[1], **data})

    def test_lines_are_saved(self):
        for make, model in ((self.order_cart, Order), (self.preorder_cart, PreOrder), (self.booked_cart, Order)):
            with self.subTest(make.__name__):
                cart = make()
                self.assertContains(self.client.get(cart[0]), '<textarea class="go-comment"')
                self.assertEqual(self.post(cart, comment=self.TYPED).status_code, 302)
                self.assertEqual(model.objects.latest('pk').comment, self.SAVED)

    def test_line_break_counts_once(self):
        for make, model in ((self.order_cart, Order), (self.preorder_cart, PreOrder), (self.booked_cart, Order)):
            with self.subTest(make.__name__):
                self.assertEqual(self.post(make(), comment='я\r\n' * 149 + 'яя').status_code, 302)
                self.assertEqual(len(model.objects.latest('pk').comment), 300)

    def test_text_is_kept_after_error(self):
        for make in (self.order_cart, self.preorder_cart, self.booked_cart):
            with self.subTest(make.__name__):
                page = self.post(make(), comment='\r\n' + self.TYPED + 'я' * 300)
                self.assertEqual(page.status_code, 200)
                # перший перенос після тега браузер відкидає, другий — введений користувачем
                self.assertContains(page, 'aria-labelledby="ct-comment-title">\n\r\nПерший\r\n\r\n&lt;b&gt;другий&lt;/b&gt;яя')
        self.assertFalse(Order.objects.exists() or PreOrder.objects.exists())

    def test_added_to_existing_from_new_line(self):
        order = self.order(comment='Було')
        self.post(self.order_cart(), comment=self.TYPED, orderAction='existing', uncompleted_orders=order.pk)
        preorder = PreOrder.objects.create(
            place=self.place, userCreated=self.boss, comment='Було', isPreorder=True, state_of_delivery='awaiting_from_customer')
        self.post(self.preorder_cart(), comment=self.TYPED, selected_non_completed_preorder=preorder.pk)
        for item in (order, preorder):
            item.refresh_from_db()
            self.assertEqual(item.comment, 'Було\n' + self.SAVED)

    def test_order_from_preorder(self):
        preorder = PreOrder.objects.create(place=self.place, isComplete=True, userCreated=self.boss, state_of_delivery='Awaiting')
        SupplyInPreorder.objects.create(supply_for_order=preorder, generalSupply=self.general, count_in_order=5)
        page = self.client.get(reverse('preorderDetail-generate-order', args=[preorder.pk]))
        self.assertContains(page, '<textarea class="go-comment"')


@web_settings
class CartToPreorderTests(TestCase):
    """Прив'язка до передзамовлення з кошика замовлення: лише спільні товари, як і в деталях замовлення."""
    order = MergeOrdersTests.order
    preorder = OrderToPreorderTests.preorder
    delivered = OrderToPreorderTests.delivered

    def setUp(self):
        OrderToPreorderTests.setUp(self)
        self.place.city_ref = City.objects.create(name='Київ')
        self.place.save()
        self.lot_b = Supply.objects.create(name='B', general_supply=self.other, supplyLot='B1', count=10, countOnHold=0)

    def submit(self, preorder, counts, button='save', **data):
        cart = OrderInCart.objects.create(userCreated=self.boss)
        data.update({'place_id': self.place.pk, button: '', 'selectedPreorder': getattr(preorder, 'pk', preorder)})
        for supply, count in counts.items():
            item = SupplyInOrderInCart.objects.create(supply=supply, supply_for_order=cart, count_in_order=1)
            data[f'count_{item.pk}'] = count
        page = self.client.post(reverse('cart'), data)
        cart.delete() if page.status_code == 200 else None
        return page

    def test_only_common_goods_are_linked_and_counted_when_sent(self):
        for state in ('accepted_by_customer', 'Awaiting', 'Partial'):
            preorder = self.preorder((self.general, 9), state=state)
            self.assertEqual(self.submit(preorder, {self.lot1: 2, self.lot2: 1, self.lot_b: 1}).status_code, 302)
            order = Order.objects.latest('pk')
            self.assertEqual(order.for_preorder, preorder)
            self.assertEqual(sorted(order.supplyinorder_set.values_list('lot', 'supply_in_preorder__supply_for_order')),
                             [('B1', None), ('L1', preorder.pk), ('L2', preorder.pk)])
            self.assertEqual(self.delivered(preorder), [state, 0])
            views.update_order_status_core(order.pk, self.boss)
            self.assertEqual(self.delivered(preorder), ['Partial', 3])

    def test_refusals_change_nothing(self):
        foreign_place = PreOrder.objects.create(
            place=Place.objects.create(name='Інша', city_ref=self.place.city_ref), state_of_delivery='Awaiting')
        SupplyInPreorder.objects.create(supply_for_order=foreign_place, generalSupply=self.general, count_in_order=5)
        both = self.preorder((self.general, 5))
        cases = [(self.preorder((self.other, 5)), {self.lot1: 1}), (self.preorder(), {self.lot1: 1}),
                 (both, {self.lot1: 0, self.lot_b: 1}), (self.preorder((self.general, 5), state='Complete'), {self.lot1: 1}),
                 (foreign_place, {self.lot1: 1}), ('abc', {self.lot1: 1})]
        for button in ('save', 'save_as_booked_order'):
            for preorder, counts in cases:
                with self.subTest(button=button, case=str(preorder)):
                    self.assertContains(self.submit(preorder, counts, button), 'role="alert"')
        self.assertFalse(Order.objects.exists() or SupplyInBookedOrder.objects.exists())
        self.lot1.refresh_from_db()
        self.assertEqual(self.lot1.countOnHold, 0)

    def test_choices(self):
        good = self.preorder((self.general, 5), (self.other, 1), state='accepted_by_customer')
        other = self.preorder((self.other, 5))
        self.preorder((self.general, 5), state='Complete')
        cart = OrderInCart.objects.create(userCreated=self.boss)
        SupplyInOrderInCart.objects.create(supply=self.lot1, supply_for_order=cart, count_in_order=1)
        page = self.client.get(reverse('cart_target', args=['order']), {'place_id': self.place.pk}).content.decode()
        self.assertEqual(page.count('data-goods='), 2)
        self.assertInHTML(f'<input class="form-check-input" type="radio" name="selectedPreorder" value="{other.pk}" disabled>', page)
        self.assertInHTML(f'<input class="form-check-input" type="radio" name="selectedPreorder" value="{good.pk}">', page)
        self.assertLess(page.index(f'value="{good.pk}"'), page.index(f'value="{other.pk}"'))

    def test_existing_order_keeps_its_preorder(self):
        preorder = self.preorder((self.general, 9))
        linked, plain = self.order((self.lot2, 1), for_preorder=preorder), self.order((self.lot2, 1))
        for order, expected in ((linked, preorder.pk), (plain, None)):
            self.assertEqual(self.submit('', {self.lot1: 2}, orderAction='existing', uncompleted_orders=order.pk).status_code, 302)
            self.assertEqual(order.supplyinorder_set.get(lot='L1').supply_in_preorder_id,
                             expected and preorder.supplyinpreorder_set.get().pk)

    def test_booking_for_preorder(self):
        preorder = self.preorder((self.general, 9))
        self.assertEqual(self.submit(preorder, {self.lot1: 2, self.lot_b: 1}, 'save_as_booked_order').status_code, 302)
        self.assertEqual(sorted(SupplyInBookedOrder.objects.values_list('lot', 'count_in_order', 'supply_in_preorder__supply_for_order')),
                         [('B1', 1, None), ('L1', 2, preorder.pk)])

    def test_delivered_goods_are_not_common(self):
        done = self.preorder((self.general, 5), (self.other, 5), state='Partial')
        done.supplyinpreorder_set.filter(generalSupply=self.general).update(count_in_order_current=5, state_of_delivery='Complete')
        # з кошика: сам поставлений товар — відмова, разом із потрібним — зв'язується лише потрібний
        self.assertContains(self.submit(done, {self.lot1: 1}), 'ще треба поставити')
        self.assertEqual(self.submit(done, {self.lot1: 1, self.lot_b: 2}).status_code, 302)
        linked, = SupplyInOrder.objects.filter(supply_in_preorder__isnull=False)
        self.assertEqual(linked.lot, 'B1')
        # додавання до замовлення, вже прив'язаного до передзамовлення
        order = Order.objects.latest('pk')
        self.submit('', {self.lot1: 1}, orderAction='existing', uncompleted_orders=order.pk)
        self.assertFalse(order.supplyinorder_set.filter(lot='L1', supply_in_preorder__isnull=False).exists())
        # у деталях замовлення — так само
        order = self.order((self.lot1, 1))
        url = reverse('order_add_to_preorder', args=[order.pk])
        self.assertContains(self.client.get(url), 'Немає що зарахувати')
        self.assertEqual(self.client.post(url, {'selectedPreorder': done.pk}).status_code, 409)
        # поставлено частину — товар ще спільний
        done.supplyinpreorder_set.filter(generalSupply=self.general).update(count_in_order_current=4)
        self.assertEqual(self.client.post(url, {'selectedPreorder': done.pk}).status_code, 200)

    def test_preorder_page_lists_orders_linked_in_any_way(self):
        preorder = self.preorder((self.general, 9), (self.other, 9))
        PreOrder.objects.filter(pk=preorder.pk).update(isClosed=True)
        first, second = preorder.supplyinpreorder_set.order_by('pk')
        by_lines = self.order((self.lot1, 1, first), (self.lot_b, 1, second))
        by_order = self.order((self.lot1, 1), for_preorder=preorder)
        related = self.order((self.lot1, 1, first))
        related.related_preorders.add(preorder)
        self.order((self.lot1, 1))
        page = self.client.get(reverse('preorderDetail', args=[preorder.pk]))
        self.assertEqual([order.pk for order in page.context['all_related_orders']], [related.pk, by_order.pk, by_lines.pk])

    def test_order_from_booked_cart_is_linked_to_preorders(self):
        """І в новому, і в доповненому замовленні видно всі передзамовлення, для яких була бронь."""
        for user in (self.customer, self.boss):
            for existing in (None, self.order((self.lot3, 1))):
                with self.subTest(user=user.username, existing=bool(existing)):
                    preorders = [self.preorder((self.general, 9)), self.preorder((self.general, 9))]
                    cart = BookedOrderInCart.objects.create(userCreated=user, place=self.place)
                    data = {'save': ''}
                    if existing:
                        data.update(orderAction='existing', uncompleted_orders=existing.pk)
                    for preorder, lot in zip(preorders, (self.lot1, self.lot2)):
                        booked = SupplyInBookedOrder.objects.create(
                            supply=lot, generalSupply=self.general, supply_for_place=self.place, count_in_order=1, date_expired=lot.expiredDate,
                            supply_in_preorder=preorder.supplyinpreorder_set.get())
                        item = BookedSupplyInOrderInCart.objects.create(supply=booked, supply_for_order=cart, count_in_order=1)
                        data[f'count_{item.pk}'] = 1
                    self.client.force_login(user)
                    with patch('supplies.booked_flow.booked_view.sendPushMsgCart'):
                        answer = self.client.post(reverse('booked_cart_details', args=[cart.pk]), data)
                    self.assertEqual(answer.status_code, 302)
                    order = existing or Order.objects.latest('pk')
                    self.assertEqual(set(order.related_preorders.all()), set(preorders))
                    page = self.client.get(reverse('orderDetail', args=[order.pk, 0]))
                    for preorder in preorders:
                        self.assertContains(page, f'№{preorder.pk}')


@web_settings
class PreorderArchiveTests(TestCase):
    """Повністю поставлене передзамовлення йде в архів у момент зміни стану, а не під час відкриття списку."""
    order = MergeOrdersTests.order
    preorder = OrderToPreorderTests.preorder

    def setUp(self):
        OrderToPreorderTests.setUp(self)
        self.place.city_ref = City.objects.create(name='Київ')
        self.place.save()

    def state(self, preorder):
        preorder.refresh_from_db()
        return preorder.state_of_delivery, preorder.isClosed

    def send(self, *lines, **fields):
        views.update_order_status_core(self.order(*lines, **fields).pk, self.boss)

    def test_sending_last_goods_archives(self):
        preorder = self.preorder((self.general, 3), (self.other, 1))
        PreOrder.objects.filter(pk=preorder.pk).update(isPinned=True)
        first, second = preorder.supplyinpreorder_set.order_by('pk')
        self.send((self.lot1, 3, first), for_preorder=preorder)
        self.assertEqual(self.state(preorder), ('Partial', False))
        self.send((self.lot2, 1, second))   # зв'язок лише в рядку
        self.assertEqual(self.state(preorder), ('Complete', True))
        self.assertFalse(preorder.isPinned)

    def test_several_lines_linked_only_by_lines(self):
        preorder = self.preorder((self.general, 3), (self.other, 1))
        first, second = preorder.supplyinpreorder_set.order_by('pk')
        self.send((self.lot1, 3, first), (self.lot2, 1, second))
        self.assertEqual(self.state(preorder), ('Complete', True))

    def test_linking_sent_order_archives(self):
        preorder, order = self.preorder((self.general, 2)), self.order((self.lot1, 2))
        views.update_order_status_core(order.pk, self.boss)
        self.client.post(reverse('order_add_to_preorder', args=[order.pk]), {'selectedPreorder': preorder.pk})
        self.assertEqual(self.state(preorder), ('Complete', True))

    def test_quantity_edit_moves_both_ways(self):
        self.boss.groups.add(Group.objects.get_or_create(name='admin')[0])
        preorder = self.preorder((self.general, 3))
        line = preorder.supplyinpreorder_set.get()
        self.send((self.lot1, 2, line), for_preorder=preorder)
        line.refresh_from_db()
        for count, expected in ((2, ('Complete', True)), (3, ('Partial', False)), (2, ('Complete', True))):
            line.count_in_order = count
            line.supply_for_order = PreOrder.objects.get(pk=preorder.pk)
            line.save_count_in_order(update_preorder_status=True)
            self.assertEqual(self.state(preorder), expected)

    def test_closed_by_hand(self):
        preorder = self.preorder((self.general, 3))
        line = preorder.supplyinpreorder_set.get()
        self.assertEqual(self.client.post(reverse('preorder_close', args=[preorder.pk])).json(), {'released': 0})
        self.assertEqual(self.state(preorder), ('Complete_Handle', True))
        self.send((self.lot1, 1, line), for_preorder=preorder)   # відправили те, що вже було зібране
        self.assertEqual(self.state(preorder), ('Complete_Handle', True))
        self.send((self.lot1, 2, line), for_preorder=preorder)
        self.assertEqual(self.state(preorder), ('Complete', True))

    def test_opening_list_changes_nothing(self):
        preorder = self.preorder((self.general, 3), state='Complete')
        self.assertEqual(self.client.get(reverse('preorders')).status_code, 200)
        self.assertEqual(self.state(preorder), ('Complete', False))


@web_settings
class PreorderBulkTests(TestCase):
    """Вікна «Закрити» й «Excel і Замовлено у виробника», повернення з архіву."""
    order = MergeOrdersTests.order
    preorder = OrderToPreorderTests.preorder
    state = PreorderArchiveTests.state

    def setUp(self):
        PreorderArchiveTests.setUp(self)

    def book(self, line, count, on_hold=0):
        booked = SupplyInBookedOrder.objects.create(
            count_in_order=count, countOnHold=on_hold, supply=self.lot1, generalSupply=self.general,
            supply_for_place=self.place, supply_in_preorder=line)
        Supply.objects.filter(pk=self.lot1.pk).update(countOnHold=F('countOnHold') + count)
        return booked

    def on_hold(self):
        return Supply.objects.get(pk=self.lot1.pk).countOnHold

    def close(self, preorder):
        return self.client.post(reverse('preorder_close', args=[preorder.pk]))

    def reopen(self, preorder):
        return self.client.post(reverse('preorder_reopen', args=[preorder.pk]))

    def test_close_releases_only_its_booking(self):
        preorder = self.preorder((self.general, 9))
        line = preorder.supplyinpreorder_set.get()
        cart = BookedOrderInCart.objects.create(place=self.place, userCreated=self.boss)
        BookedSupplyInOrderInCart.objects.create(supply=self.book(line, 4), count_in_order=2, supply_for_order=cart)
        foreign = self.book(None, 5)
        self.assertEqual(self.close(preorder).json(), {'released': 4})
        self.assertEqual(self.state(preorder), ('Complete_Handle', True))
        self.assertEqual((list(SupplyInBookedOrder.objects.all()), self.on_hold()), ([foreign], 5))
        self.assertFalse(BookedOrderInCart.objects.exists())
        self.assertEqual(self.close(preorder).status_code, 409)
        self.assertEqual(self.on_hold(), 5)

    def test_goods_in_unsent_order_stay(self):
        preorder = self.preorder((self.general, 9))
        line = preorder.supplyinpreorder_set.get()
        booked = self.book(line, 5)
        order = self.order((self.lot1, 2, line, booked))
        page = self.client.get(reverse('preorder_close_modal'), {'ids': preorder.pk}).content.decode()
        for text in ('Бронь буде знято: 3 шт.', 'Не поставлено: 9 шт.', f'Не відправлено: №{order.pk}'):
            self.assertIn(text, page)
        self.assertEqual(self.close(preorder).json(), {'released': 3})
        self.assertEqual(self.on_hold(), 2)
        views.update_order_status_core(order.pk, self.boss)
        line.refresh_from_db()
        self.assertEqual((line.count_in_order_current, self.on_hold(), SupplyInBookedOrder.objects.count()), (2, 0, 0))
        self.assertEqual(self.state(preorder), ('Complete_Handle', True))

    def test_reopen_state(self):
        for delivered, sent, expected, confirmed in (
                (2, '2026-01-01', 'Partial', True), (0, '2026-01-01', 'accepted_by_customer', True),
                (0, None, 'awaiting_from_customer', False)):
            preorder = self.preorder((self.general, 3))
            preorder.supplyinpreorder_set.update(count_in_order_current=delivered)
            PreOrder.objects.filter(pk=preorder.pk).update(dateSent=sent)
            self.close(preorder)
            page = self.client.get(reverse('preorderDetail', args=[preorder.pk])).content.decode()
            archive = self.client.get(reverse('preorders'), {'archive_mode': '1'}).content.decode()
            for html in (page, archive):
                self.assertIn(reverse('preorder_reopen', args=[preorder.pk]), html)
            self.assertEqual(self.reopen(preorder).status_code, 200)
            self.assertEqual(self.state(preorder), (expected, False))
            self.assertEqual(preorder.isComplete, confirmed)
            self.assertEqual(self.reopen(preorder).status_code, 409)

    def test_nothing_to_reopen(self):
        preorder = self.preorder((self.general, 3))
        preorder.supplyinpreorder_set.update(count_in_order_current=3)
        self.close(preorder)
        archive = self.client.get(reverse('preorders'), {'archive_mode': '1'}).content.decode()
        self.assertNotIn(reverse('preorder_reopen', args=[preorder.pk]), archive)
        self.assertEqual(self.reopen(preorder).status_code, 409)
        self.assertEqual(self.state(preorder), ('Complete_Handle', True))

    def test_excel_changes_only_accepted(self):
        states = ('awaiting_from_customer', 'accepted_by_customer', 'Awaiting', 'Partial')
        preorders = [self.preorder((self.general, 3), state=state) for state in states]
        data = {'ids': [preorder.pk for preorder in preorders]}
        window = self.client.get(reverse('preorder_order_modal'), {'ids': ','.join(map(str, data['ids']))})
        self.assertEqual((window.context['change_count'], window.context['forming_count']), (1, 1))
        with patch('supplies.preorder_bulk.generate_list_of_xls_from_preorders_list', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse('preorder_order_excel'), data)
        self.assertEqual([self.state(p)[0] for p in preorders], list(states))
        answer = self.client.post(reverse('preorder_order_excel'), data)
        self.assertTrue(answer.content.startswith(b'PK'))
        self.assertEqual([self.state(p)[0] for p in preorders],
                         ['awaiting_from_customer', 'Awaiting', 'Awaiting', 'Partial'])
        self.assertEqual(self.client.post(reverse('preorder_order_excel'), {'ids': ['x']}).status_code, 409)

    def test_access(self):
        preorder = self.preorder((self.general, 3))
        worker = get_user_model().objects.create_user('worker', password='x')
        worker.groups.add(Group.objects.get(name='empl'))
        for user in (self.customer, worker):
            self.client.force_login(user)
            for name in ('preorder_close', 'preorder_reopen'):
                self.assertEqual(self.client.post(reverse(name, args=[preorder.pk])).status_code, 404)
            self.assertEqual(self.client.post(reverse('preorder_order_excel'), {'ids': [preorder.pk]}).status_code, 404)
            for name in ('preorder_close_modal', 'preorder_order_modal'):
                self.assertEqual(self.client.get(reverse(name), {'ids': preorder.pk}).status_code, 404)
        self.assertEqual(self.state(preorder), ('Awaiting', False))


@web_settings
class ExcelExportTests(TestCase):
    """Усі файли Excel: справжні числа й дати, назва файлу, борг передзамовлень."""
    order = MergeOrdersTests.order
    preorder = OrderToPreorderTests.preorder
    book = PreorderBulkTests.book

    def setUp(self):
        PreorderArchiveTests.setUp(self)

    def sheets(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertRegex(response['Content-Disposition'], r"^attachment; filename\*=utf-8''[\w%.-]+\.xlsx$")
        return load_workbook(BytesIO(response.content)).worksheets

    def table(self, sheet):
        """Рядки під шапкою: [{назва колонки: значення}]"""
        rows = list(sheet.iter_rows(values_only=True))
        top = next(i for i, row in enumerate(rows) if row[0] == '№')
        return [dict(zip(rows[top], row)) for row in rows[top + 1:]]

    def selected(self, *preorders):
        return self.sheets(self.client.post(
            reverse('preorders'), {'print_choosed': '', 'xls_preorder_print_buttons': [p.pk for p in preorders]}))

    def test_stock(self):
        Supply.objects.filter(pk=self.lot2.pk).update(countOnHold=100)
        Supply.objects.filter(pk=self.lot1.pk).update(countOnHold=30)
        for button, counts in (('xls_button', {'L1': 70, 'L3': 100}), ('all_xls_button', {'L1': 100, 'L2': 100, 'L3': 100})):
            sheet, = self.sheets(self.client.get(reverse('childSupply'), {button: ''}))
            rows = self.table(sheet)
            self.assertEqual({row['LOT']: row['К-ть'] for row in rows}, counts)
            self.assertEqual(rows[0]['Тер.прид.'], datetime.datetime(2028, 1, 1))
            self.assertIsNone(rows[0]['Пакування / Тести'])

    def test_booked_delivery_devices(self):
        self.book(None, 7)
        sheet, = self.sheets(self.client.get(f'/clientsInfo/{self.place.pk}/booked_supplies_list', {'xls_button': ''}))
        self.assertEqual([row['К-ть'] for row in self.table(sheet)], [7])
        for lines in (0, 2):
            delivery = DeliveryOrder.objects.create()
            for _ in range(lines):
                DeliverySupplyInCart.objects.create(
                    delivery_order=delivery, general_supply=self.general, isRecognized=True, count=4, supplyLot='L',
                    expiredDate=datetime.date(2028, 1, 1))
            sheet, = self.sheets(self.client.post(reverse('delivery_order_export_to_excel', args=[delivery.pk])))
            self.assertEqual([row['К-ть'] for row in self.table(sheet)], [4] * lines)
        Device.objects.create(general_device=GeneralDevice.objects.create(name='Прилад'), in_place=self.place, serial_number='007')
        sheet, = self.sheets(self.client.get(reverse('devices_render_to_xls')))
        self.assertEqual(self.table(sheet)[0]['Серійний номер'], '007')
        self.assertEqual(self.client.get('/allDevices/export-to-xls-en').status_code, 404)

    def test_order_file(self):
        self.place.name = 'ТОВ "Лаб: 1/2"\nфілія'
        self.place.save()
        order = self.order((self.lot1, 2), (self.lot2, 3), comment='=1+1')
        GeneralSupply.objects.filter(pk=self.general.pk).update(name='=1+1')
        response = self.client.get(reverse('orderDetailCsv', args=[order.pk]))
        sheet, = self.sheets(response)
        rows = self.table(sheet)
        self.assertEqual([(row['LOT'], row['К-ть']) for row in rows], [('L1', 2), ('L2', 3)])
        with ZipFile(BytesIO(response.content)) as archive:   # назва товару — текст, а не формула
            self.assertNotIn(b'<f>', archive.read('xl/worksheets/sheet1.xml'))
        self.assertIn('Позицій: 1, штук: 5', [row[0].value for row in sheet.iter_rows()])

    def test_selected_orders_without_lots_on_stock(self):
        """Замовлення відправили, поки сторінка була відкрита: партій на складі вже немає."""
        first, second = self.order((self.lot1, 100)), self.order((self.lot2, 5), (self.lot3, 1))
        again = self.order((self.lot2, 2))
        views.update_order_status_core(first.pk, self.boss)
        sheet, = self.sheets(self.client.post(reverse('orders'), {
            'export_to_excel_choosed': '', 'register_exls_selected_buttons': [first.pk, second.pk, again.pk]}))
        self.assertEqual([(row['LOT'], row['К-ть']) for row in self.table(sheet)], [('L1', 100), ('L2', 7), ('L3', 1)])

    def test_preorders_debt_and_summary(self):
        big, small, done = (self.preorder(*lines) for lines in (
            ((self.general, 20), (self.other, 4)), ((self.general, 5),), ((self.general, 3),)))
        line = big.supplyinpreorder_set.order_by('pk').first()
        line.count_in_order_current = 2
        line.save()
        booked = self.book(line, 6)
        self.order((self.lot1, 4, line, booked))   # з броні: уже враховано в броні
        self.order((self.lot2, 3, line))           # зі складу
        sent = self.order((self.lot3, 1, line))    # відправлене враховано в поставленому
        views.update_order_status_core(sent.pk, self.boss)
        done.supplyinpreorder_set.update(count_in_order_current=3)
        sheets = self.selected(big, small, done)
        self.assertEqual([sheet.title for sheet in sheets], ['Зведено', f'№{small.pk}', f'№{big.pk}'])
        summary = {row['Назва товару']: row for row in self.table(sheets[0])}
        # 20 − 3 поставлено − 6 у броні − 3 у замовленні = 8; плюс 5 з другого передзамовлення
        self.assertEqual((summary['Тест A']['К-ть'], summary['Тест B']['К-ть']), (13, 4))
        self.assertEqual(summary['Тест A']['Передзамовлення: к-ть'], f'№{small.pk}: 5, №{big.pk}: 8')
        self.assertIn(f'Немає що поставляти: №{done.pk}', [row[0].value for row in sheets[0].iter_rows()])
        self.assertEqual([row['До поставки'] for row in self.table(sheets[2])], [8, 4])
        everything, = self.sheets(self.client.get(reverse('preorderDetailCsvAll', args=[big.pk])))
        self.assertEqual([row['К-ть'] for row in self.table(everything)], [20, 4])
        nothing, = self.selected(done)
        self.assertEqual(self.table(nothing), [])

    def test_analytics(self):
        self.sheets(self.client.get(reverse('preorder_items_table_to_xls', args=[self.place.pk])))
        self.preorder((self.general, 3))
        self.preorder((self.general, 4))
        sheet, = self.sheets(self.client.get(reverse('preorder_items_table_to_xls', args=[self.place.pk])))
        self.assertEqual([(row['Загальна кількість'], row['Середня кількість']) for row in self.table(sheet)], [(7, 3.5)])
        statistics, goods = self.sheets(self.client.get(reverse('analytics_report_to_xls', args=[self.place.pk])))
        self.assertEqual(statistics['B2'].value, 2)
        self.assertEqual(self.table(goods)[0]['Загальна кількість'], 7)

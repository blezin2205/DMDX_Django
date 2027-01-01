import datetime
import json
from collections import Counter
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from . import NPViews, views
from .models import (
    GeneralSupply, NPDeliveryCreatedDetailInfo, Order, Place, PreOrder, StatusNPParselFromDoucmentID,
    Supply, SupplyInBookedOrder, SupplyInOrder, SupplyInPreorder,
)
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

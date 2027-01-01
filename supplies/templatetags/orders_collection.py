"""Теги для компактних колекцій замовлень/передзамовлень (плитки, рядки, таблиця).

Групування й колір стану рахуємо тут, а не в шаблоні: шаблон тоді лишається
однаковим для всіх трьох виглядів, а порядок груп збігається з сортуванням
кверісету (`_orders_default_ordering` / `_preorders_list_queryset`).
"""

from urllib.parse import urlsplit

from django import template

register = template.Library()

# Коди НП, за яких відправлення ще в дорозі (дзеркалить _ORDER_NP_TRANSIT_STATUS_CODES).
NP_TRANSIT_STATUS_CODES = {
    '1', '2', '3', '4', '41', '5', '6', '7', '8', '10', '11', '12',
    '101', '102', '103', '104', '105', '106', '111', '112',
}
NP_DELIVERED_STATUS_CODES = {'9', '10', '11'}

PREORDER_STATE_META = {
    'awaiting_from_customer': {
        'label': 'Формується замовником', 'chip': 'oc-chip--info',
        'state': 'draft', 'icon': 'bi-pencil-square', 'order': 1,
    },
    'accepted_by_customer': {
        'label': 'Підтверджено замовником', 'chip': 'oc-chip--accent',
        'state': 'confirmed', 'icon': 'bi-check2-all', 'order': 2,
    },
    'Awaiting': {
        'label': 'Замовлено у виробника', 'chip': 'oc-chip--amber',
        'state': 'pending', 'icon': 'bi-truck', 'order': 3,
    },
    'Partial': {
        'label': 'Частково поставлено', 'chip': 'oc-chip--amber',
        'state': 'urgent', 'icon': 'bi-hourglass-split', 'order': 4,
    },
    'Complete': {
        'label': 'Повністю поставлено', 'chip': 'oc-chip--green',
        'state': 'done', 'icon': 'bi-check-circle', 'order': 5,
    },
    'Complete_Handle': {
        'label': 'Повністю поставлено (закрито вручну)', 'chip': 'oc-chip--green',
        'state': 'done', 'icon': 'bi-check-circle', 'order': 6,
    },
}

_UNKNOWN_PREORDER_STATE = {
    'label': 'Без статусу', 'chip': '', 'state': 'archive',
    'icon': 'bi-dash-circle', 'order': 99,
}


def _np_statuses(order):
    return list(getattr(order, 'statusnpparselfromdoucmentid_set').all())


@register.filter(name='order_state_class')
def order_state_class(order):
    """Клас колірної смуги зліва для замовлення."""
    if not order.isComplete:
        # date_send_is_* порівнюють з датою і падають на None — звідси перевірка поля.
        if order.dateToSend and (order.date_send_is_today() or order.date_send_is_expired()):
            return 'oc-s-urgent'
        return 'oc-s-pending'
    for status in _np_statuses(order):
        if status.status_code in NP_TRANSIT_STATUS_CODES and status.status_code not in NP_DELIVERED_STATUS_CODES:
            return 'oc-s-transit'
    return 'oc-s-sent'


@register.filter(name='preorder_state_meta')
def preorder_state_meta(order):
    meta = PREORDER_STATE_META.get(order.state_of_delivery, _UNKNOWN_PREORDER_STATE)
    if order.isClosed:
        meta = dict(meta, state='archive')
    return meta


@register.filter(name='preorder_state_class')
def preorder_state_class(order):
    return 'oc-s-' + preorder_state_meta(order)['state']


@register.filter(name='group_orders')
def group_orders(orders):
    """Закріплені / В очікуванні / Відправлені — у тому ж порядку, що й сортування списку."""
    pinned, pending, sent = [], [], []
    for order in orders:
        if order.isPinned:
            pinned.append(order)
        elif order.isComplete:
            sent.append(order)
        else:
            pending.append(order)
    groups = [
        ('Закріплені', pinned),
        ('В очікуванні обробки', pending),
        ('Відправлені', sent),
    ]
    return [{'label': label, 'items': items, 'pinned': items is pinned} for label, items in groups if items]


@register.filter(name='group_preorders')
def group_preorders(orders):
    """Закріплені зверху, далі групи за станом поставки; порядок — як у сортуванні кверісету."""
    buckets = {}
    for order in orders:
        meta = preorder_state_meta(order)
        key = (-1, 'Закріплені') if order.isPinned else (meta['order'], meta['label'])
        buckets.setdefault(key, []).append(order)
    return [
        {'label': label, 'items': items, 'pinned': order == -1}
        for (order, label), items in sorted(buckets.items(), key=lambda kv: kv[0][0])
    ]


@register.filter(name='user_initials')
def user_initials(user):
    if not user:
        return '—'
    name = f'{user.first_name} {user.last_name}'.strip() or user.get_username()
    parts = [p for p in name.replace('"', ' ').replace('«', ' ').replace('»', ' ').split() if p]
    return ''.join(p[0] for p in parts[:2]).upper() or '—'


@register.filter(name='user_full_name')
def user_full_name(user):
    if not user:
        return ''
    return f'{user.first_name} {user.last_name}'.strip() or user.get_username()


@register.simple_tag(takes_context=True)
def orders_next_url(context):
    """Куди повертатися з деталей замовлення.

    У HTMX-фрагменті request.path — це адреса самого фрагмента (list-refresh тощо),
    тому беремо адресу сторінки, з якої прийшов запит.
    """
    explicit = context.get('orders_next_url')
    if explicit:
        return explicit
    request = context['request']
    current = request.headers.get('HX-Current-URL') if request.headers.get('HX-Request') else None
    if not current and request.method == 'POST' and request.path.startswith('/orders_update_status/'):
        current = request.headers.get('Referer')  # cart.js шле звичайний fetch
    if current:
        parts = urlsplit(current)
        if parts.path.startswith('/') and not parts.path.startswith('//'):
            return f'{parts.path}?{parts.query}' if parts.query else parts.path
    return request.get_full_path()


NP_TERMS = {
    'Sender': 'Відправник',
    'Recipient': 'Одержувач',
    'ThirdPerson': 'Третя особа',
    'Cash': 'Готівка',
    'NonCash': 'Безготівка',
}


@register.filter(name='np_term')
def np_term(value):
    """Значення з API Нової Пошти українською; невідоме показуємо як є."""
    return NP_TERMS.get(value, value)

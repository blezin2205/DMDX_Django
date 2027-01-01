from .topbar_cart_counts import (
    empty_topbar_cart_count_data,
    is_full_document_request,
    topbar_cart_count_context,
)


def cart_count_data(request):
    """
    cartCountData для header (бейджі замовлень/передзамовлень, попередження staff).
    Рахуємо лише на повному завантаженні сторінки — не на HTMX/AJAX фрагментах.
    Оновлення cart/precart/booked бейджів — через окремі hx-get ендпоінти з явним контекстом.
    """
    if not is_full_document_request(request):
        return {'cartCountData': empty_topbar_cart_count_data()}
    return topbar_cart_count_context(request)


def orders_view_mode(request):
    """
    Вигляд списків замовлень/передзамовлень (плитки / рядки / таблиця).
    Потрібен і на повній сторінці, і в HTMX-фрагментах: окрема картка
    (order_preview_cel / preorder_preview_cell) рендериться зі свопом у вже
    намальований список і має збігатися з ним за розміткою.
    """
    from .models import ORDERS_VIEW_MODE_DEFAULT

    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {
            'orders_view_mode': ORDERS_VIEW_MODE_DEFAULT,
            'preorders_view_mode': ORDERS_VIEW_MODE_DEFAULT,
            'orders_group_by_status': True,
            'collection_table_available': True,
        }
    app_settings = user.get_app_settings()
    user_agent = getattr(request, 'user_agent', None)
    is_mobile = bool(user_agent and user_agent.is_mobile)

    def mode(field):
        value = getattr(app_settings, field, ORDERS_VIEW_MODE_DEFAULT)
        # Таблиця на телефоні — це горизонтальний скрол замість списку, тож там плитки.
        if is_mobile and value == 'table':
            return 'grid'
        return value

    return {
        'orders_view_mode': mode('orders_view_mode'),
        'preorders_view_mode': mode('preorders_view_mode'),
        'orders_group_by_status': bool(getattr(app_settings, 'orders_group_by_status', True)),
        'collection_table_available': not is_mobile,
    }

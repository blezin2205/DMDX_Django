import datetime

from django.db import models, transaction
from django.utils import timezone
from django.contrib.sessions.models import Session
from django.contrib.auth.models import AbstractUser, Group
from django.contrib.postgres.fields import ArrayField
import barcode
from barcode.writer import ImageWriter
from io import BytesIO
from django.core.files import File
from django.db.models import Q
from django.db.models import Count, Sum
from cloudinary import uploader
from cloudinary.models import CloudinaryField
from django import forms
import cloudinary
from django.core.serializers import serialize
from django.http import JsonResponse
from django.forms.models import model_to_dict
from django.forms import ModelForm, Form
from .NPModels import *
import json
from googletrans import Translator


class CustomUser(AbstractUser):
    last_seen = models.DateTimeField(null=True, blank=True, db_index=True)
    np_contact_sender_ref = models.CharField(max_length=100, null=True)
    mobNumber = models.CharField(max_length=100, null=True)
    np_sender_ref = models.CharField(max_length=100, null=True)
    np_last_choosed_delivery_place_id = models.SmallIntegerField(blank=True, null=True)
    
    def isAllowToEditAndCreateActions(self):
        return self.is_admin() or self.is_engineer() or self.is_staff or self.is_superuser or self.isClient()

    def get_user_place_id(self):
        place = self.place_set.order_by('id').first()
        return place.id if place else "NO EXIST"

    def _in_auth_group(self, name):
        """Membership check; one group query per user per request when groups aren't prefetched."""
        from .user_request_cache import ensure_user_group_names

        return name in ensure_user_group_names(self)

    def isClient(self):
        return self._in_auth_group('client')

    # Backward-compatible alias (some code calls snake_case)
    def is_client(self):
        return self.isClient()

    def is_employee(self):
        return self._in_auth_group('empl')

    def is_admin(self):
        return self._in_auth_group('admin')

    def is_engineer(self):
        return self._in_auth_group('engineer')

    def get_role(self):
        if self.is_admin():
            return 'admin'
        elif self.is_employee():
            return 'empl'
        elif self.isClient():
            return 'client'
        elif self.is_engineer():
            return 'engineer'
        return None

    def get_app_settings(self):
        cache_attr = '_dmdx_app_settings_cache'
        if hasattr(self, cache_attr):
            return getattr(self, cache_attr)
        from .app_settings_fields import APP_SETTINGS_CREATE_DEFAULTS
        user_settings = AppSettings.objects.filter(userCreated=self).order_by('id')
        app_settings = user_settings.first()
        if app_settings is None:
            # Блокуємо рядок користувача, щоб паралельні запити не створили два записи
            with transaction.atomic():
                CustomUser.objects.select_for_update().get(pk=self.pk)
                app_settings = user_settings.first() or AppSettings.objects.create(
                    userCreated=self, **APP_SETTINGS_CREATE_DEFAULTS)
        setattr(self, cache_attr, app_settings)
        return app_settings
    
    def is_allow_to_edit_preorder(self):
        return self.get_app_settings().enable_preorder_editing_awaiting_state and self.isAllowToEditAndCreateActions()

    def __str__(self):
        return f'{self.first_name} {self.last_name}'


class TelegramAuthenticatedSession(models.Model):
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='telegram_sessions')
    telegram_user_id = models.BigIntegerField(unique=True)
    username = models.CharField(max_length=255)
    first_name = models.CharField(max_length=255, blank=True, null=True)
    last_name = models.CharField(max_length=255, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_activity = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.telegram_user_id} -> {self.username}'


class TelegramPendingLogin(models.Model):
    telegram_user_id = models.BigIntegerField(unique=True)
    requested_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'pending login {self.telegram_user_id}'


ORDERS_VIEW_MODE_CHOICES = (
    ('grid', 'Плитки'),
    ('rows', 'Рядки'),
    ('table', 'Таблиця'),
)
ORDERS_VIEW_MODE_VALUES = tuple(value for value, _ in ORDERS_VIEW_MODE_CHOICES)
ORDERS_VIEW_MODE_DEFAULT = 'grid'


class AppSettings(models.Model):
    userCreated = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True)
    push_new_orders = models.BooleanField(default=True)
    push_new_orders_clients_only = models.BooleanField(default=False)
    push_new_preorders = models.BooleanField(default=True)
    push_new_preorders_clients_only = models.BooleanField(default=False)
    enable_show_other_booked_cart = models.BooleanField(default=False)
    disable_order_confirmation_send_action = models.BooleanField(default=False)
    enable_preorder_editing_awaiting_state = models.BooleanField(default=False)
    home_show_edit_mode = models.BooleanField(default=True, verbose_name='Режим редагування (головна)')
    home_show_order_cart = models.BooleanField(default=True, verbose_name='Кошик замовлення (головна)')
    home_show_precart = models.BooleanField(default=True, verbose_name='Кошик передзамовлення (головна)')
    home_show_smn = models.BooleanField(default=True, verbose_name='Показати SMN (головна)')
    orders_view_mode = models.CharField(
        max_length=10,
        choices=ORDERS_VIEW_MODE_CHOICES,
        default=ORDERS_VIEW_MODE_DEFAULT,
        verbose_name='Вигляд списку замовлень',
    )
    preorders_view_mode = models.CharField(
        max_length=10,
        choices=ORDERS_VIEW_MODE_CHOICES,
        default=ORDERS_VIEW_MODE_DEFAULT,
        verbose_name='Вигляд списку передзамовлень',
    )
    orders_group_by_status = models.BooleanField(
        default=True, verbose_name='Групувати списки за статусом'
    )

    def __str__(self):
        return self.userCreated


class SenderNPPlaceInfo(models.Model):
    cityName = models.CharField(max_length=200, blank=True)
    addressName = models.CharField(max_length=200, blank=True)
    city_ref_NP = models.CharField(max_length=100, blank=True)
    address_ref_NP = models.CharField(max_length=100, blank=True)
    deliveryType = models.CharField(max_length=20, blank=True)
    for_user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, null=True, related_name='sender_np_places')

    def __str__(self):
        return f'{self.cityName}, {self.addressName}'

    class Meta:
        verbose_name = 'Місце відправки НП'
        verbose_name_plural = 'Місця відправок НП'


class RegisterNPInfo(models.Model):
    barcode_string = models.CharField(max_length=200)
    register_url = models.CharField(max_length=800, blank=True)
    barcode = models.ImageField(upload_to='images/', blank=True)
    barcode_url = models.CharField(max_length=800, blank=True, null=True)
    date = models.CharField(max_length=200)
    register_ref = models.CharField(max_length=100, blank=True)
    documentsId = ArrayField(models.CharField(max_length=400), blank=True, null=True)
    for_orders = ArrayField(models.CharField(max_length=400), blank=True, null=True)

    def __str__(self):
        return str(self.barcode_string)

    def save(self, *args, **kwargs):
        EAN = barcode.get_barcode_class('code128')
        ean = EAN(f'{self.barcode_string}', writer=ImageWriter())
        buffer = BytesIO()
        ean.write(buffer)
        self.barcode.save(f'{self.barcode_string}.png', File(buffer), save=False)
        uploader.upload(self.barcode, public_id=f'{self.barcode_string}', unique_filename=False, overwrite=True,
                        folder='register_np_barcodes')
        srcURL = cloudinary.CloudinaryImage(f'register_np_barcodes/{self.barcode_string}').build_url()
        self.barcode_url = srcURL
        return super().save(*args, **kwargs)


class CreateParselModel(models.Model):
    class PaymentUserType(models.TextChoices):
        ВІДПРАВНИК = "Sender"
        ОТРИМУВАЧ = "Recipient"

    class PaymentMoneyType(models.TextChoices):
        БЕЗГОТІВКОВИЙ = "NonCash"
        ГОТІВКА = "Cash"

    payment_user_type = models.CharField(choices=PaymentUserType.choices, max_length=12,
                                         default=PaymentUserType.ВІДПРАВНИК)
    payment_money_type = models.CharField(choices=PaymentMoneyType.choices, max_length=12,
                                          default=PaymentMoneyType.БЕЗГОТІВКОВИЙ)
    sender_np_place = models.ForeignKey(SenderNPPlaceInfo, on_delete=models.SET_NULL, null=True)
    cargo_type = models.CharField(
        choices=CargoType.choices(),
        max_length=20,
        default=CargoType.PARCEL.value
    )
    width = models.PositiveIntegerField()
    length = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    weight = models.PositiveIntegerField()
    seatsAmount = models.PositiveIntegerField(default=1)
    description = models.CharField(max_length=200, default="Товари медичного призначення")
    cost = models.PositiveIntegerField(null=True, blank=True, default=300)
    dateDelivery = models.DateField(auto_now_add=True)

    @property
    def cargo_type_display(self):
        return self.get_cargo_type_display()


class City(models.Model):
    name = models.CharField(max_length=50, null=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = 'Місто'
        verbose_name_plural = 'Міста'


class Category(models.Model):
    name = models.CharField(max_length=50, null=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = 'Категорія'
        verbose_name_plural = 'Категорії'


class GeneralSupply(models.Model):
    name = models.CharField(max_length=500, null=True)
    ref = models.CharField(max_length=50, null=True, blank=True)
    SMN_code = models.CharField(max_length=50, null=True, blank=True)
    package_and_tests = models.CharField(max_length=50, null=True, blank=True)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True)
    image = CloudinaryField("Image", overwrite=True, resource_type="image", transformation={"quality": "auto:eco"},
                            format="jpg", null=True, default=None, blank=True, folder='general_supply_media')

    def __str__(self):
        try:
            name = self.name
        except:
            name = "NO NAME"

        return name

    def to_json(self):
        general_supply_dict = model_to_dict(self)
        serialized = json.dumps(general_supply_dict)

        # Deserialize the JSON to a Python object (optional)
        # deserialized_data = json.loads(json_data)
        return serialized

    class Meta:
        verbose_name = 'Товар (назва)'
        verbose_name_plural = 'Товари (назва)'


class SupplySaveFromScanApiModel(models.Model):
    smn = models.CharField(max_length=50, null=True, blank=True)
    supplyLot = models.CharField(max_length=50, null=True, blank=True)
    expiredDate = models.DateField(null=True)
    count = models.PositiveIntegerField(null=True, blank=True)


class Supply(models.Model):
    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=500, null=True, blank=True)
    general_supply = models.ForeignKey(GeneralSupply, on_delete=models.CASCADE, null=True, related_name='general')
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True)
    ref = models.CharField(max_length=50, null=True, blank=True)
    supplyLot = models.CharField(max_length=50, null=True, blank=True)
    count = models.PositiveIntegerField(null=True, blank=True)
    countOnHold = models.PositiveIntegerField(null=True, blank=True, default=0)
    preCountOnHold = models.PositiveIntegerField(null=True, blank=True, default=0)
    dateCreated = models.DateField(null=True, auto_now_add=True)
    expiredDate = models.DateField(null=True)

    def date_is_good(self):
        return self.expiredDate > timezone.now().date()

    def date_is_expired(self):
        return self.expiredDate < timezone.now().date()

    def date_is_today(self):
        return self.expiredDate == timezone.now().date()

    def isInCart(self):
        return SupplyInOrderInCart.objects.get(supply_id=self.id).exists()

    def getTotalOnHold(self):
        return self.countOnHold + self.preCountOnHold

    def availableCount(self):
        return self.count - self.getTotalOnHold()


    def __str__(self):
        name = "No name"
        try:
            name = self.general_supply.name
        except:
            pass
        return name

    class Meta:
        verbose_name = 'Товар'
        verbose_name_plural = 'Товари'


from django.db.models import Q


class Place(models.Model):
    name = models.CharField(max_length=200)
    city_ref = models.ForeignKey(City, on_delete=models.SET_NULL, null=True)
    city = models.CharField(max_length=100, null=True, blank=True)
    address = models.CharField(max_length=100, null=True, blank=True)
    link = models.CharField(max_length=300, null=True, blank=True)
    user = models.ManyToManyField(CustomUser, blank=True)
    allowed_categories = models.ManyToManyField(Category, blank=True)
    organization_code = models.CharField(max_length=10, null=True, blank=True)
    ref_NP = models.CharField(max_length=100, null=True, blank=True)
    worker_NP = models.OneToOneField('Workers', on_delete=models.SET_NULL, null=True, blank=True)
    address_NP = models.OneToOneField('DeliveryPlace', on_delete=models.SET_NULL, null=True, blank=True, unique=True)
    isAddedToNP = models.BooleanField(default=False, blank=True)
    isPrivatePlace = models.BooleanField(default=False, blank=True)
    isDocumentsRequired = models.BooleanField(default=True, blank=True)
    name_in_NP = models.CharField(max_length=200, null=True, blank=True)

    def get_place_name(self):
        return f'{self.name}, {self.city_ref.name}'

    def get_place_name_en(self):
        """
        Get place name translated to English
        """
        try:
            translator = Translator()
            translated = translator.translate(self.name, src='uk', dest='en')
            return translated.text
        except Exception:
            # If translation fails, return original name
            return self.name

    def isHaveUncompletedPreorders(self):
        if self.preorder_set.exists():
            if self.preorder_set.filter(state_of_delivery='Awaiting').exists() or self.preorder_set.filter(
                    state_of_delivery='Partial').exists():
                return True
            else:
                return False
        else:
            return False

    def getUcompletePreorderSet(self):
        return self.preorder_set.filter(Q(state_of_delivery='Awaiting') | Q(state_of_delivery='Partial'))

    def __str__(self):
        return f'{self.name}, {self.city_ref.name}'

    class Meta:
        verbose_name = 'Організація'
        verbose_name_plural = 'Організації'


class DeliveryPlace(models.Model):
    cityName = models.CharField(max_length=200, blank=True)
    addressName = models.CharField(max_length=200, blank=True)
    city_ref_NP = models.CharField(max_length=100, blank=True)
    address_ref_NP = models.CharField(max_length=100, blank=True)
    deliveryType = models.CharField(max_length=20, blank=True)
    for_place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True, related_name='delivery_places')

    def __str__(self):
        return f'{self.cityName}, {self.addressName}'

    class Meta:
        verbose_name = 'Місце доставки НП'
        verbose_name_plural = 'Місця доставок для організацій НП'


class Workers(models.Model):
    name = models.CharField(max_length=100)
    secondName = models.CharField(max_length=100, null=True)
    middleName = models.CharField(max_length=100, null=True, blank=True)
    telNumber = models.CharField(max_length=12, default='38')
    position = models.CharField(max_length=100, null=True, blank=True)
    for_place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True, related_name='workers')
    ref_NP = models.CharField(max_length=100, null=True, blank=True)
    ref_counterparty_NP = models.CharField(max_length=100, null=True, blank=True)

    def __str__(self):
        user_np_type = None
        try:
            telNumber = self.telNumber
            counterpartyRef = self.ref_counterparty_NP
            if counterpartyRef is not None and counterpartyRef == settings.NOVA_POSHTA_SENDER_DMDX_REF_PRIVATE_COUNTERAGENT:
                user_np_type = ', (Приватна особа)'
            elif counterpartyRef is not None:
                user_np_type = ', (Організація)'
        except:
            user_np_type = ''
            telNumber = ''
        return f'{self.name} {self.secondName}{user_np_type} {telNumber}'

    def get_full_name(self):
        full_name = self.name
        if self.middleName:
            full_name += " " + self.middleName
        if self.secondName:
            full_name += " " + self.secondName

        return full_name

    def get_np_status(self):
        counterpartyRef = self.ref_counterparty_NP
        user_np_type = None
        if counterpartyRef is not None and counterpartyRef == settings.NOVA_POSHTA_SENDER_DMDX_REF_PRIVATE_COUNTERAGENT:
            user_np_type = 'Приватна особа'
        elif counterpartyRef is not None:
            user_np_type = 'Організація'
        return user_np_type

    class Meta:
        verbose_name = 'Працівник'
        verbose_name_plural = 'Працівники'


class ServiceNote(models.Model):
    id = models.AutoField(primary_key=True)
    description = models.TextField(null=True)
    dateCreated = models.DateField(null=True, blank=True, auto_now_add=True)
    for_place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True)
    from_user = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True)

    def __str__(self):
        return f' №{self.id}, {self.for_place.name}, {self.for_place.city}'

    class Meta:
        verbose_name = 'Сервісна замітка'
        verbose_name_plural = 'Сервісні замітки'



class PreOrder(models.Model):
    userCreated = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True)
    place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True)
    dateCreated = models.DateField(auto_now_add=True, null=True)
    dateSent = models.DateField(null=True, blank=True)
    isComplete = models.BooleanField(default=False)
    isPinned = models.BooleanField(default=False)
    isPreorder = models.BooleanField(default=False, blank=True)
    comment = models.CharField(max_length=300, null=True, blank=True)
    dateToOrdered = models.DateField(null=True, blank=True)
    isClosed = models.BooleanField(default=False)

    STATE_CHOICES = (
        ('awaiting_from_customer', 'Формується замовником'),
        ('accepted_by_customer', 'Підтверджено замовником'),
        ('Awaiting', 'Замовлено у виробника'),
        ('Partial', 'Частково поставлено'),
        ('Complete', 'Повністю поставлено'),
        ('Complete_Handle', 'Повністю поставлено(Закрито вручну)'),
    )
    state_of_delivery = models.CharField(max_length=50, choices=STATE_CHOICES, default='awaiting_from_customer')
    
    def checkIfCartSupsExistInSelf(self):
        """
        Check if any supplies from the cart exist in this preorder.
        
        Args:
            sups_in_cart: List of Supply objects to check
            
        Returns:
            bool: True if any of the supplies exist in the preorder, False otherwise
        """
        try:
            orderInCart = OrderInCart.objects.first()
            sups_in_cart = orderInCart.supplyinorderincart_set.all()
            general_sups = [sup.supply.general_supply for sup in sups_in_cart]
            preorder_sups = self.supplyinpreorder_set.all()
            
            # Check if any of the cart supplies exist in the preorder
            for cart_sup in general_sups:
                if preorder_sups.filter(generalSupply=cart_sup).exists():
                    return True
        except:
            return False
        
        # Check if any of the cart supplies exist in the preorder
        for cart_sup in general_sups:
            if preorder_sups.filter(generalSupply=cart_sup).exists():
                return True
                
        return False

    def __str__(self):
        return f'презаказ № {self.id}, для {self.place.name}, от {self.dateSent}'

    def get_state_of_delivery_value(self):
        return self.get_state_of_delivery_display()

    def checkIfUncompletedDeliveryPreordersExist(self):
        return PreOrder.objects.filter(Q(state_of_delivery='Awaiting') | Q(state_of_delivery='Partial')).exists()
    
    def checkIfUncompletedPreordersExist(self):
        return PreOrder.objects.filter(Q(state_of_delivery='Awaiting') | Q(state_of_delivery='Partial') | Q(state_of_delivery='accepted_by_customer')).exists()

    def isAvailableToEdit(self):
        return (self.state_of_delivery == 'awaiting_from_customer' or self.state_of_delivery == 'accepted_by_customer')

    def should_track_delivery_status_on_quantity_edit(self):
        """Статуси поставки при ± — лише на етапі Partial/Complete, не раніше."""
        if not self.isComplete:
            return False
        return self.state_of_delivery not in (
            'awaiting_from_customer',
            'accepted_by_customer',
            'Awaiting',
        )

    def update_order_state_of_delivery_status(self):
        """Стан передзамовлення за станом його рядків. Поки нічого не поставлено, стан до поставки не змінюється.

        Повністю поставлене одразу йде в архів; якщо після правки кількості знову є що поставити — повертається.
        """
        with transaction.atomic():
            # дві відправки одночасно: друга чекає й бачить рядки, які зарахувала перша
            locked = PreOrder.objects.select_for_update().filter(pk=self.pk).first()
            if locked is None:
                return
            before = locked.state_of_delivery
            self.state_of_delivery, self.isClosed = before, locked.isClosed
            states = list(self.supplyinpreorder_set.values_list('state_of_delivery', flat=True))
            if not states:
                return
            if all(state == 'Complete' for state in states):
                self.archive('Complete')
                return
            if before == 'Complete_Handle':
                return   # закрите вручну лишається закритим
            not_started = before in ('awaiting_from_customer', 'accepted_by_customer', 'Awaiting')
            if not_started and all(state == 'Awaiting' for state in states):
                return
            self.state_of_delivery = 'Partial'
            if before == 'Complete':
                self.isClosed = False
            self.save(update_fields=['state_of_delivery', 'isClosed'])

    def archive(self, state):
        """Поставлене (саме чи закрите вручну) передзамовлення переходить в архів."""
        self.state_of_delivery = state
        self.isClosed = self.isComplete = True
        self.isPinned = False
        self.save(update_fields=['state_of_delivery', 'isClosed', 'isComplete', 'isPinned'])

    class Meta:
        verbose_name = 'Передзамовлення'
        verbose_name_plural = 'Передзамовлення'


# class BookedOrder(models.Model):
#     userCreated = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True)
#     for_preorder = models.ForeignKey(PreOrder, on_delete=models.SET_NULL, null=True, blank=True)
#     place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True)
#     dateCreated = models.DateField(auto_now_add=True, null=True)
#     isComplete = models.BooleanField(default=False)
#     isPreorder = models.BooleanField(default=False, blank=True)
#     comment = models.CharField(max_length=300, null=True, blank=True)
#
#     STATE_CHOICES = (
#         ('Awaiting', 'Створено'),
#         ('Partial', 'Частково поставлено'),
#         ('Complete', 'Повністю поставлено'),
#     )
#     state_of_delivery = models.CharField(max_length=50, choices=STATE_CHOICES, default='Awaiting')
#
#     def __str__(self):
#         return f'Бронь № {self.id}, для {self.place.name}, от {self.dateCreated}'
#
#     def get_state_of_delivery_value(self):
#         return self.get_state_of_delivery_display()
#
#     def checkIfUncompletedDeliveryPreordersExist(self):
#         return PreOrder.objects.filter(Q(state_of_delivery='Awaiting') | Q(state_of_delivery='Partial')).exists()
#
#     class Meta:
#         verbose_name = 'Бронювання'
#         verbose_name_plural = 'Бронювання'


class Order(models.Model):
    userCreated = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True)
    userSent = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, related_name='sent_orders')
    for_preorder = models.ForeignKey(PreOrder, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='orders_for_preorder')
    related_preorders = models.ManyToManyField(PreOrder, blank=True, related_name='related_orders')
    place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True)
    dateCreated = models.DateField(auto_now_add=True, null=True)
    dateSent = models.DateField(null=True, blank=True)
    isComplete = models.BooleanField(default=False)
    isPinned = models.BooleanField(default=False)
    isMerged = models.BooleanField(default=False)
    comment = models.CharField(max_length=300, null=True, blank=True)
    documentsId = ArrayField(models.CharField(max_length=200), blank=True, null=True)
    dateToSend = models.DateField(null=True, blank=True)
    
    def date_send_is_good(self):
        return self.dateToSend > timezone.now().date()

    def date_send_is_expired(self):
        return self.dateToSend < timezone.now().date()

    def date_send_is_today(self):
        return self.dateToSend == timezone.now().date()

    def isForPreorderOrItemHasPreorder(self):
        return self.supplyinorder_set.filter(supply_in_preorder__isnull=False)

    def waybills(self):
        """Накладні НП у порядку створення; у кожної .tracking — її статус або None, якщо НП ще не відповіла."""
        statuses = {status.docNumber: status for status in self.statusnpparselfromdoucmentid_set.all()}
        documents = sorted(self.npdeliverycreateddetailinfo_set.all(), key=lambda document: document.id)
        for document in documents:
            document.tracking = statuses.get(document.document_id)
        return documents

    def isClientCreated(self):
        return self.userCreated.isClient()
    
    def isUncompletedPreorderForPlaceExist(self):
        return self.place.preorder_set.filter(Q(state_of_delivery='Awaiting') | Q(state_of_delivery='Partial') | Q(state_of_delivery='accepted_by_customer')).exists()
    
    def add_preorder_to_related(self, preorder):
        if self.for_preorder:
            self.related_preorders.add(self.for_preorder)
            self.for_preorder = None
            self.save(update_fields=['for_preorder'])
        self.related_preorders.add(preorder)   

    def __str__(self):
        return f'Заказ № {self.id}, для {self.place.name}, от {self.dateSent}'

    class Meta:
        verbose_name = 'Замовлення'
        verbose_name_plural = 'Замовлення'


class NPDeliveryCreatedDetailInfo(models.Model):
    document_id = models.CharField(max_length=50)
    ref = models.CharField(max_length=50)
    cost_on_site = models.PositiveIntegerField()
    estimated_time_delivery = models.CharField(max_length=12)
    recipient_worker = models.CharField(max_length=200, null=True, blank=True)
    recipient_address = models.CharField(max_length=200, null=True, blank=True)
    for_order = models.ForeignKey(Order, on_delete=models.CASCADE, null=True)
    userCreated = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self):
        return f'Накладна № {self.document_id}, для замовлення №{self.for_order_id}'

    @property
    def status_code(self):
        return self.tracking.status_code if self.tracking else ''

    @property
    def is_deletable(self):
        return self.tracking is None or self.tracking.is_document_deletable

    @property
    def is_gone(self):
        """У НП такої накладної вже немає: її видалено (2) або не знайдено (3)."""
        return self.status_code in ('2', '3')

    class Meta:
        verbose_name = 'НП Інфо по накладним'
        verbose_name_plural = 'НП Накладні'


# Статуси НП, за яких накладну можна видалити: 1 — створена, але не передана до відправки;
# 102, 103 — відмова. Використовують кнопка в деталях замовлення і run_evening_task.
NP_DELETABLE_STATUS_CODES = ('1', '102', '103')


class StatusNPParselFromDoucmentID(models.Model):
    status_code = models.CharField(max_length=50)
    status_desc = models.CharField(max_length=200)
    docNumber = models.CharField(max_length=50)
    for_order = models.ForeignKey(Order, on_delete=models.CASCADE, null=True)
    counterpartyRecipientDescription = models.CharField(max_length=500, blank=True, null=True)
    documentWeight = models.CharField(max_length=50, blank=True, null=True)
    factualWeight = models.CharField(max_length=50, blank=True, null=True)
    payerType = models.CharField(max_length=50, blank=True, null=True)
    seatsAmount = models.CharField(max_length=50, blank=True, null=True)
    phoneRecipient = models.CharField(max_length=50, blank=True, null=True)
    scheduledDeliveryDate = models.CharField(max_length=50, blank=True, null=True)
    documentCost = models.CharField(max_length=50, blank=True, null=True)
    paymentMethod = models.CharField(max_length=50, blank=True, null=True)
    warehouseSender = models.CharField(max_length=300, blank=True, null=True)
    dateCreated = models.CharField(max_length=50, blank=True, null=True)
    dateScan = models.CharField(max_length=50, blank=True, null=True)
    actualDeliveryDate = models.CharField(max_length=50, blank=True, null=True)
    recipientDateTime = models.CharField(max_length=50, blank=True, null=True)
    recipientAddress = models.CharField(max_length=300, blank=True, null=True)
    recipientFullNameEW = models.CharField(max_length=300, blank=True, null=True)
    cargoDescriptionString = models.CharField(max_length=300, blank=True, null=True)
    announcedPrice = models.CharField(max_length=50, blank=True, null=True)

    @property
    def is_document_deletable(self):
        return self.status_code in NP_DELETABLE_STATUS_CODES


class SupplyInPreorder(models.Model):
    count_in_order = models.PositiveIntegerField(null=True, blank=True)
    count_in_order_current = models.PositiveIntegerField(default=0)
    generalSupply = models.ForeignKey(GeneralSupply, on_delete=models.SET_NULL, null=True, blank=True)
    supply_for_order = models.ForeignKey(PreOrder, on_delete=models.CASCADE, null=True)
    STATE_CHOICES = (
        ('Awaiting', 'Очікується'),
        ('Partial', 'Частково поставлено'),
        ('Complete', 'Повністю поставлено'),
    )
    state_of_delivery = models.CharField(max_length=20, choices=STATE_CHOICES, default='Awaiting')

    def get_booked_count(self):
        sups_booked_count = self.supplyinbookedorder_set.all().aggregate(total_count=Sum('count_in_order'))[
            "total_count"]
        if sups_booked_count:
            return sups_booked_count
        else:
            return 0

    @property
    def delivered_count(self):
        return self.count_in_order_current or 0

    @property
    def can_decrement(self):
        ordered = self.count_in_order or 0
        return ordered > self.delivered_count

    def recalculate_state_of_delivery(self):
        ordered = self.count_in_order or 0
        delivered = self.delivered_count
        if delivered <= 0:
            self.state_of_delivery = 'Awaiting'
        elif ordered - delivered <= 0:
            self.state_of_delivery = 'Complete'
        else:
            self.state_of_delivery = 'Partial'
        return self.state_of_delivery

    def save_count_in_order(self, *, update_preorder_status=False):
        """Зберігає count_in_order і за потреби оновлює state_of_delivery рядка та передзамовлення."""
        preorder = self.supply_for_order
        fields = ['count_in_order']
        if preorder and preorder.should_track_delivery_status_on_quantity_edit():
            self.recalculate_state_of_delivery()
            fields.append('state_of_delivery')
        self.save(update_fields=fields)
        if update_preorder_status and preorder and preorder.should_track_delivery_status_on_quantity_edit():
            preorder.update_order_state_of_delivery_status()

    def check_if_in_sup_in_rder_exist_booked_sup(self):
        return self.supplyinorder_set.filter(supply_in_booked_order__isnull=False).exists()

    def __str__(self):
        name = None
        if self.generalSupply:
            name = self.generalSupply.name

        return f'ID order: {self.supply_for_order.id} | name: {name}'

    class Meta:
        verbose_name = 'Товар в Передзамовленні'
        verbose_name_plural = 'Товари в Передзамовленнях'


class SupplyInBookedOrder(models.Model):
    count_in_order = models.PositiveIntegerField(null=True, blank=True)
    countOnHold = models.PositiveIntegerField(null=True, blank=True, default=0)
    generalSupply = models.ForeignKey(GeneralSupply, on_delete=models.CASCADE, null=True, blank=True)
    supply = models.ForeignKey(Supply, on_delete=models.CASCADE, null=True, blank=True)
    supply_for_place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True, blank=True)
    supply_in_preorder = models.ForeignKey(SupplyInPreorder, on_delete=models.SET_NULL, null=True, blank=True)
    lot = models.CharField(max_length=100, null=True, blank=True)
    date_expired = models.DateField(null=True)
    date_created = models.DateField(null=True, blank=True)
    internalName = models.CharField(max_length=500, null=True, blank=True)
    internalRef = models.CharField(max_length=100, null=True, blank=True)

    @property
    def get_sub_el_with_in_cart(self):
        count_in_order_in_cart = 0
        cart_item = getattr(self, 'bookedsupplyinorderincart', None)
        if cart_item is not None:
            count_in_order_in_cart = cart_item.count_in_order
        cond = self.count_in_order - self.countOnHold - count_in_order_in_cart
        return cond <= 0

    @property
    def count_not_in_orders(self):
        """Скільки ще можна взяти в замовлення (countOnHold — те, що вже там)."""
        return max((self.count_in_order or 0) - (self.countOnHold or 0), 0)

    @property
    def free_count(self):
        """Те саме, але без покладеного в кошик."""
        in_cart = getattr(self, 'bookedsupplyinorderincart', None)
        return max(self.count_not_in_orders - ((in_cart.count_in_order or 0) if in_cart else 0), 0)

    @property
    def expiry_state(self):
        today = timezone.localdate()
        if not self.date_expired or self.date_expired > today:
            return 'good'
        return 'today' if self.date_expired == today else 'expired'

    def hasSupply(self):
        return self.supply.inSupply.exists()

    def __str__(self):
        try:
            orderId = self.id
        except:
            orderId = 'No ID'

        try:
            name = self.generalSupply.name
        except:
            name = 'No Name'

        try:
            supname = self.supply.name
        except:
            supname = 'No Name'

        return f'ID order: {orderId} | name: {name}'

    class Meta:
        verbose_name = 'Товар в бронюванні'
        verbose_name_plural = 'Товари в бронюванні'


class SupplyInOrder(models.Model):
    count_in_order = models.PositiveIntegerField(null=True, blank=True)
    generalSupply = models.ForeignKey(GeneralSupply, on_delete=models.SET_NULL, null=True, blank=True,
                                      related_name='inGeneralSupp')
    supply = models.ForeignKey(Supply, on_delete=models.SET_NULL, null=True, blank=True, related_name='inSupply')
    supply_in_preorder = models.ForeignKey(SupplyInPreorder, on_delete=models.SET_NULL, null=True, blank=True)
    supply_for_order = models.ForeignKey(Order, on_delete=models.CASCADE, null=True)
    supply_in_booked_order = models.ForeignKey(SupplyInBookedOrder, on_delete=models.SET_NULL, null=True, blank=True)
    lot = models.CharField(max_length=100, null=True, blank=True)
    date_expired = models.DateField(null=True)
    date_created = models.DateField(null=True, blank=True)
    internalName = models.CharField(max_length=500, null=True, blank=True)
    internalRef = models.CharField(max_length=100, null=True, blank=True)

    def date_is_good(self):
        return self.date_expired > self.supply_for_order.dateCreated

    def date_is_expired(self):
        return self.date_expired < self.supply_for_order.dateCreated

    def date_is_today(self):
        return self.date_expired == self.supply_for_order.dateCreated

    def hasSupply(self):
        return self.supply.inSupply.exists()

    def check_if_has_plus_button(self):
        if self.supply_in_booked_order:
            available = self.supply_in_booked_order.count_in_order - self.supply_in_booked_order.countOnHold
            return available > 0
        else:
            return self.supply.count - self.supply.countOnHold > 0

    def __str__(self):
        try:
            orderId = self.supply_for_order.id
        except:
            orderId = 'No ID'

        try:
            name = self.generalSupply.name
        except:
            name = 'No Name'

        try:
            supname = self.supply.name
        except:
            supname = 'No Name'

        return f'ID order: {orderId} | name: {name}'

    class Meta:
        verbose_name = 'Товар в замовленні'
        verbose_name_plural = 'Товари в замовленнях'


class OrderInCart(models.Model):
    userCreated = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True)
    place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True)
    dateCreated = models.DateField(auto_now_add=True, null=True)
    dateSent = models.DateField(null=True, blank=True)
    isComplete = models.BooleanField(default=False)
    comment = models.CharField(max_length=300, null=True, blank=True)

    def __str__(self):
        return f'Заказ № {self.id}'

    class Meta:
        verbose_name = 'Замовлення в корзині'
        verbose_name_plural = 'Замовлення в корзині'

    @property
    def get_cart_items(self):
        orderitems = self.supplyinorderincart_set.all()
        total = sum([item.count_in_order for item in orderitems])
        return total


class SupplyInOrderInCart(models.Model):
    count_in_order = models.PositiveIntegerField(null=True, blank=True, default=0)
    supply = models.OneToOneField(Supply, on_delete=models.SET_NULL, null=True, blank=True)
    supply_for_order = models.ForeignKey(OrderInCart, on_delete=models.CASCADE, null=True)
    lot = models.CharField(max_length=50, null=True, blank=True)
    date_expired = models.DateField(null=True)
    date_created = models.DateField(null=True, blank=True)

    def __str__(self):
        return f'Товар: для замовлення в коризні '

    class Meta:
        verbose_name = 'Товар в замовленні в корзині'
        verbose_name_plural = 'Товари в замовленні в коризні'


class PreorderInCart(models.Model):
    userCreated = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True)
    place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True)
    dateCreated = models.DateField(auto_now_add=True, null=True)
    dateSent = models.DateField(null=True, blank=True)
    isComplete = models.BooleanField(default=False)
    comment = models.CharField(max_length=300, null=True, blank=True)

    def __str__(self):
        return f'передЗаказ № {self.id}'

    class Meta:
        verbose_name = 'передЗамовлення в корзині'
        verbose_name_plural = 'передЗамовлення в корзині'

    @property
    def get_cart_items(self):
        orderitems = self.supplyinpreorderincart_set.all()
        total = sum([item.count_in_order for item in orderitems])
        return total


class SupplyInPreorderInCart(models.Model):
    count_in_order = models.PositiveIntegerField(null=True, blank=True, default=0)
    supply = models.ForeignKey(Supply, on_delete=models.SET_NULL, null=True, blank=True)
    supply_for_order = models.ForeignKey(PreorderInCart, on_delete=models.CASCADE, null=True)
    lot = models.CharField(max_length=50, null=True, blank=True)
    date_expired = models.DateField(null=True, blank=True)
    date_created = models.DateField(null=True, blank=True)
    general_supply = models.ForeignKey(GeneralSupply, on_delete=models.CASCADE, null=True, blank=True)

    def __str__(self):
        return f'Товар: для передзамовлення в коризні '

    class Meta:
        verbose_name = 'Товар в передзамовленні в корзині'
        verbose_name_plural = 'Товари в передзамовленні в коризні'


class BookedOrderInCart(models.Model):
    userCreated = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True)
    place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True)
    dateCreated = models.DateField(auto_now_add=True, null=True)
    dateSent = models.DateField(null=True, blank=True)
    isComplete = models.BooleanField(default=False)
    comment = models.CharField(max_length=300, null=True, blank=True)

    def __str__(self):
        return f'Заказ № {self.id}'

    class Meta:
        verbose_name = 'Бронювання в корзині'
        verbose_name_plural = 'Бронювання в корзині'

    @property
    def get_cart_items(self):
        orderitems = self.bookedsupplyinorderincart_set.all()
        total = sum([item.count_in_order for item in orderitems])
        return total

    def has_uncomplete_orders(self):
        return self.place.order_set.filter(isComplete=False).exists()


class BookedSupplyInOrderInCart(models.Model):
    count_in_order = models.PositiveIntegerField(null=True, blank=True, default=0)
    supply = models.OneToOneField(SupplyInBookedOrder, on_delete=models.CASCADE, null=True, blank=True)
    supply_for_order = models.ForeignKey(BookedOrderInCart, on_delete=models.CASCADE, null=True)
    lot = models.CharField(max_length=50, null=True, blank=True)
    date_expired = models.DateField(null=True)
    date_created = models.DateField(null=True, blank=True)

    def __str__(self):
        return f'Товар: для Бронюванні в коризні '

    def date_is_good(self):
        return self.date_expired > timezone.now().date()

    def date_is_expired(self):
        return self.date_expired < timezone.now().date()

    def date_is_today(self):
        return self.date_expired == timezone.now().date()

    class Meta:
        verbose_name = 'Товар в Бронюванні в корзині'
        verbose_name_plural = 'Товари в Бронюванні в коризні'


class GeneralDevice(models.Model):
    name = models.CharField(max_length=50, null=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = 'Прилад (назва)'
        verbose_name_plural = 'Прилади (назва)'


class Device(models.Model):
    general_device = models.ForeignKey(GeneralDevice, on_delete=models.CASCADE, null=True)
    serial_number = models.CharField(max_length=50, null=True, blank=True)
    in_place = models.ForeignKey(Place, on_delete=models.CASCADE, null=True)
    date_installed = models.DateField(null=True, blank=True)
    image = CloudinaryField("Image", overwrite=True, resource_type="image", transformation={"quality": "auto:eco"},
                            format="jpg", null=True, default=None, blank=True, folder='device_media')
    in_city = models.ForeignKey(City, on_delete=models.CASCADE, null=True)

    def __str__(self):
        return f'{self.id}'

    class Meta:
        verbose_name = 'Прилад'
        verbose_name_plural = 'Прилади'


class DeliveryOrder(models.Model):
    date_created = models.DateField(null=True, blank=True, auto_now_add=True)
    comment = models.TextField(null=True, blank=True)
    from_user = models.ForeignKey(CustomUser, on_delete=models.SET_NULL, null=True)
    isHasBeenSaved = models.BooleanField(default=False)


class DeliverySupplyInCart(models.Model):
    barcode = models.CharField(max_length=300, null=True, blank=True)
    SMN_code = models.CharField(max_length=300, null=True, blank=True)
    general_supply = models.ForeignKey(GeneralSupply, on_delete=models.CASCADE, null=True)
    supplyLot = models.CharField(max_length=50, null=True, blank=True)
    count = models.PositiveIntegerField(null=True, blank=True)
    expiredDate_desc = models.CharField(max_length=50, null=True, blank=True)
    expiredDate = models.DateField(null=True, blank=True)
    isRecognized = models.BooleanField(default=False)
    isHandleAdded = models.BooleanField(default=False)
    supply = models.ForeignKey(Supply, on_delete=models.SET_NULL, null=True, blank=True)
    delivery_order = models.ForeignKey(DeliveryOrder, on_delete=models.CASCADE, null=True)

    def date_is_good(self):
        return self.expiredDate > self.delivery_order.date_created

    def date_is_expired(self):
        return self.expiredDate < self.delivery_order.date_created

    def date_is_today(self):
        return self.expiredDate == self.delivery_order.date_created

    def __str__(self):
        return f'{self.general_supply}'

    class Meta:
        verbose_name = 'Додані товари з поставки'
        verbose_name_plural = 'Додані товари з поставки'


class FcmDevice(models.Model):
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='fcm_devices')
    token = models.CharField(max_length=255, unique=True, db_index=True)
    platform = models.CharField(max_length=20, default='android')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'FCM пристрій'
        verbose_name_plural = 'FCM пристрої'

    def __str__(self):
        return f'{self.user.username} ({self.platform})'

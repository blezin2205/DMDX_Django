import datetime
import pytz

import requests
from django.urls import reverse, reverse_lazy
from .generate_order import ORDER_COMMENT_MAX, clean_comment
from .models import *
from .query_utils import places_for_filter_queryset, place_choice_label, uk_sort_key
from django.forms import ModelForm, Form
from django import forms
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm
from django.contrib.auth.models import Group
from crispy_forms.helper import FormHelper
from crispy_forms.layout import Submit, Layout, MultiField, Div
from django.forms import formset_factory
# from dynamic_forms import  DynamicField, DynamicFormMixin
from django.utils.safestring import mark_safe

class UploadFileForm(forms.Form):
    file = forms.FileField()

class AppSettingsForm(ModelForm):
    class Meta:

        model = AppSettings
        fields = ['enable_show_other_booked_cart',
                  'disable_order_confirmation_send_action',
                  'enable_preorder_editing_awaiting_state']
        labels = {
            'enable_show_other_booked_cart': 'Показувати бронювання всіх користувачів',
            'disable_order_confirmation_send_action': 'Відправляти замовлення без підтвердження',
            'enable_preorder_editing_awaiting_state': 'Редагувати передзамовлення в будь-якому статусі',
        }
        help_texts = {
            'enable_show_other_booked_cart': 'Лічильник броні у шапці рахує кошики всіх користувачів, а не лише ваших організацій.',
            'disable_order_confirmation_send_action': 'Кнопка «Відправити» у списку замовлень спрацює одразу, без запитання «Ви впевнені?».',
            'enable_preorder_editing_awaiting_state': 'Кількість і товари можна змінювати й після того, як передзамовлення пішло в роботу.',
        }


class CreateNPParselForm(ModelForm):
    class Meta:
        model = CreateParselModel
        exclude = ['seatsAmount']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_action = reverse_lazy('create_np_document_for_order', kwargs={'order_id': self.instance.id})
        self.helper.form_method = 'POST'
        self.helper.add_input(Submit('submit', 'Підтвердити'))

        self.fields['payment_user_type'].label = "Хто платить за доставку"
        self.fields['payment_money_type'].label = "Тип оплати"
        self.fields['cargo_type'].label = "Тип вантажу"
        self.fields['width'].label = "Ширина (см)"
        self.fields['length'].label = "Довжина (см)"
        self.fields['height'].label = "Висота (см)"
        self.fields['weight'].label = "Вага (кг)"
        self.fields['description'].label = "Опис"
        self.fields['cost'].label = "Оціночна вартість (грн)"
        self.fields['dateDelivery'].label = "Дата відправки"
        self.fields['sender_np_place'].label = "Звідки відправляємо"
        self.fields['sender_np_place'].empty_label = 'Виберіть адресу'
        # «сьогодні» рахується на кожне відкриття, а не один раз під час запуску сервера
        today = datetime.datetime.now(pytz.timezone('Europe/Kiev')).date()
        self.fields['dateDelivery'].initial = today
        self.fields['dateDelivery'].widget.attrs['min'] = today.isoformat()

    payment_user_type = forms.ChoiceField(choices=CreateParselModel.PaymentUserType.choices)
    payment_money_type = forms.ChoiceField(choices=CreateParselModel.PaymentMoneyType.choices)
    cargo_type = forms.ChoiceField(choices=CargoType.choices(), initial=CargoType.PARCEL.value)
    weight = forms.DecimalField(max_digits=5)
    dateDelivery = forms.DateField(widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))


class GeneralSupplyForm(ModelForm):
    class Meta:
        model = GeneralSupply
        fields = '__all__'


class CreateClientForm(ModelForm):
    class Meta:
        model = Place
        exclude = ['city', 'user', 'ref_NP', 'address_NP', 'worker_NP', 'isAddedToNP', 'name_in_NP']

    def __init__(self, *args, **kwargs):
        super(CreateClientForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper(self)
        self.helper.form_action = reverse_lazy('addClient')
        self.helper.form_method = 'POST'
        self.helper.add_input(Submit('submit', 'Зберегти'))
        self.fields['name'].label = "Назва організації"
        self.fields['city_ref'].label = "Місто"
        self.fields['address'].label = "Адреса"
        self.fields['link'].label = "Посилання на карту"
        self.fields['organization_code'].label = "ЄДРПОУ"
        self.fields['allowed_categories'].label = "Дозволені категорії"
        self.fields['isPrivatePlace'].label = "Приватна організація"
        self.fields['isDocumentsRequired'].label = "Потрібні документи для замовлень"
        self.fields['city_ref'].widget.attrs.update({'class': 'form-select'})
        self.fields['allowed_categories'].widget = forms.CheckboxSelectMultiple()
        self.fields['allowed_categories'].queryset = Category.objects.order_by('name')

        cities = self.fields['city_ref']
        cities.empty_label = 'Виберіть місто'
        cities.choices = sorted(cities.choices, key=lambda choice: (choice[0] != '', uk_sort_key(choice[1])))

    def clean(self):
        data = super().clean()
        if data.get('name') and data.get('city_ref') and Place.objects.filter(
                name__iexact=data['name'], city_ref=data['city_ref']).exists():
            self.add_error('name', 'Організація з такою назвою в цьому місті вже є')
        return data

    def clean_organization_code(self):
        orgCode = self.cleaned_data['organization_code']
        if orgCode and len(orgCode) != 8:
            raise forms.ValidationError("ЄДРПОУ має 8 цифр!")
        if orgCode and not orgCode.isdigit():
            raise forms.ValidationError("Тільки цифри")
        return orgCode


class ClientForm(ModelForm):
    class Meta:
        model = Place
        exclude = ['city', 'user', 'ref_NP', 'isAddedToNP', 'name_in_NP']
        labels = {
            'name': 'Назва організації', 'city_ref': 'Місто', 'address': 'Адреса', 'link': 'Посилання на карту',
            'allowed_categories': 'Дозволені категорії', 'organization_code': 'ЄДРПОУ',
            'isPrivatePlace': 'Приватна організація', 'isDocumentsRequired': 'Потрібні документи для замовлень',
            'address_NP': 'Адреса доставки', 'worker_NP': 'Контактна особа-отримувач',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        categories = self.fields['allowed_categories']
        categories.widget = forms.CheckboxSelectMultiple()
        categories.queryset = Category.objects.order_by('name')
        cities = self.fields['city_ref']
        cities.empty_label = 'Виберіть місто'
        cities.choices = sorted(cities.choices, key=lambda choice: (choice[0] != '', uk_sort_key(choice[1])))
        # лише адреси й контакти цієї організації; контакт потрібен збережений у Новій Пошті
        for name, queryset in (
                ('address_NP', self.instance.delivery_places.order_by('cityName', 'addressName')),
                ('worker_NP', self.instance.workers.filter(ref_NP__isnull=False, ref_counterparty_NP__isnull=False))):
            self.fields[name].empty_label = 'Не вибрано'
            self.fields[name].queryset = queryset
        self.fields['organization_code'].widget.attrs.update({'inputmode': 'numeric', 'autocomplete': 'off'})

    def clean_organization_code(self):
        code = (self.cleaned_data.get('organization_code') or '').strip()
        # старий код із 7 цифр не має заважати зберегти решту полів
        if not code or code == (self.initial.get('organization_code') or '').strip():
            return code or None
        if not (code.isascii() and code.isdigit()):
            raise forms.ValidationError('Тільки цифри')
        if len(code) != 8:
            raise forms.ValidationError('ЄДРПОУ має 8 цифр')
        return code


class ClientFormForParcel(ModelForm):
    class Meta:
        model = Place
        fields = ['address_NP', 'worker_NP']


    def __init__(self, *args, **kwargs):
        super(ClientFormForParcel, self).__init__(*args, **kwargs)
        self.fields['address_NP'].label = "Адреса отримувача"
        self.fields['worker_NP'].label = "Контактна особа-отримувач"


class WorkerForm(ModelForm):
    class Meta:
        model = Workers
        exclude = ['for_place', 'ref_NP', 'ref_counterparty_NP']

    def __init__(self, *args, **kwargs):
        super(WorkerForm, self).__init__(*args, **kwargs)
        self.fields['name'].label = "Ім'я"
        self.fields['secondName'].label = "Прізвище"
        self.fields['middleName'].label = "По-батькові"
        self.fields['telNumber'].label = "Телефон"
        self.fields['position'].label = "Посада"

    def clean_telNumber(self):
        telNumber = self.cleaned_data['telNumber']
        if telNumber and len(str(telNumber)) != 12:
            raise forms.ValidationError("Номер телефону має бути 12 цифр!")
        return telNumber

    def clean_name(self):
        return self.cleaned_data['name'].capitalize()
    def clean_secondName(self):
        return self.cleaned_data['secondName'].capitalize()
    def clean_middleName(self):
        if self.cleaned_data['middleName']:
            return self.cleaned_data['middleName'].capitalize()



class CreateUserForm(UserCreationForm):
    places = forms.ModelMultipleChoiceField(
        queryset=Place.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple(),
        label="Організації (Place)",
        help_text="Клікніть по потрібних організаціях, щоб вибрати кілька"
    )
    allowed_categories = forms.ModelMultipleChoiceField(
        queryset=Category.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple(),
        label="Дозволені категорії",
        help_text=mark_safe("Клікніть по потрібних категоріях, щоб вибрати кілька<br>Обрані категорії буде додано до всіх вибраних організацій")
    )

    class Meta:
        model = CustomUser
        fields = ['username', 'first_name', 'last_name', 'password1', 'password2' ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].label = "Логін"
        self.fields['first_name'].label = "Ім'я"
        self.fields['last_name'].label = "Прізвище"
        self.fields['password1'].label = "Пароль"
        self.fields['password2'].label = "Підтвердження пароля"
        self.fields['places'].queryset = Place.objects.select_related('city_ref').order_by('name')
        self.fields['allowed_categories'].queryset = Category.objects.order_by('name')

    def save(self, commit=True):
        user = super().save(commit=commit)
        # Ensure user has a primary key before assigning M2M
        if commit:
            user.save()
            selected_places = self.cleaned_data.get('places')
            selected_categories = self.cleaned_data.get('allowed_categories')
            if selected_places:
                for place in selected_places:
                    place.user.add(user)
                    if selected_categories:
                        place.allowed_categories.add(*selected_categories)
            try:
                client_group = Group.objects.get(name='client')
                user.groups.add(client_group)
            except Group.DoesNotExist:
                pass
        else:
            # If commit=False, defer M2M assignment to caller after saving user
            self._pending_places = list(self.cleaned_data.get('places', []))
            self._pending_categories = list(self.cleaned_data.get('allowed_categories', []))
            self._pending_add_client_group = True
        return user

    def apply_pending_relations(self, user):
        """Call this after saving user when form.save(commit=False) was used."""
        selected_places = getattr(self, '_pending_places', [])
        selected_categories = getattr(self, '_pending_categories', [])
        if selected_places:
            for place in selected_places:
                place.user.add(user)
                if selected_categories:
                    place.allowed_categories.add(*selected_categories)
        if getattr(self, '_pending_add_client_group', False):
            try:
                client_group = Group.objects.get(name='client')
                user.groups.add(client_group)
            except Group.DoesNotExist:
                pass


class LoginForm(AuthenticationForm):
    class Meta:
      model = CustomUser
      fields = '__all__'


class ServiceNoteForm(ModelForm):
    class Meta:
      model = ServiceNote
      fields = ['description', 'for_place']

    def __init__(self, *args, **kwargs):
        super(ServiceNoteForm, self).__init__(*args, **kwargs)
        place_qs = places_for_filter_queryset()
        self.fields['for_place'].queryset = place_qs
        self.fields['for_place'].label_from_instance = place_choice_label
        self.fields['for_place'].empty_label = None
        self.fields['for_place'].widget = forms.RadioSelect(choices=self.fields['for_place'].choices)
        self.fields['description'].label = "Опис виконаних робіт"
        self.fields['for_place'].label = "Клієнт"


class SupplyForm(ModelForm):
    class Meta:
        model = Supply
        # fields = ['supplyLot', 'count', 'countOnHold', 'expiredDate']
        fields = ['supplyLot', 'count', 'expiredDate']
        widgets = {
            'supplyLot': forms.TextInput(attrs={'style': 'min-width: 150px;'}),
            'count': forms.NumberInput(attrs={
                'style': 'min-width: 50px;',
                'required': True
            }),
            'countOnHold': forms.NumberInput(attrs={
                'style': 'min-width: 50px;',
                'required': False
            }),
            'expiredDate': forms.TextInput(attrs={
                'style': 'min-width: 150px;',
                'pattern': r'\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])',
                'placeholder': 'YYYY-MM-DD',
                'title': 'Введіть дату в форматі YYYY-MM-DD'
            }),
        }
        
    def __init__(self, *args, **kwargs):
        super(SupplyForm, self).__init__(*args, **kwargs)
        self.fields['supplyLot'].label = "LOT"
        self.fields['count'].label = "Кількість"
        self.fields['count'].required = True
        # self.fields['countOnHold'].label = "Кількість на резерві"
        self.fields['expiredDate'].label = "Термін придатності"

    def clean_expiredDate(self):
        date_value = self.cleaned_data['expiredDate']
        if isinstance(date_value, datetime.date):
            return date_value
        try:
            date = datetime.datetime.strptime(date_value, '%Y-%m-%d').date()
            return date
        except ValueError:
            raise forms.ValidationError('Введіть дату в форматі YYYY-MM-DD')


class NewSupplyForm(ModelForm):
    class Meta:
        model = Supply
        fields = ['supplyLot', 'count', 'expiredDate', 'name', 'ref', 'category']

class NewGeneralSupplyForm(ModelForm):
    class Meta:
        model = GeneralSupply
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super(NewGeneralSupplyForm, self).__init__(*args, **kwargs)
        self.fields['name'].label = "Назва"
        self.fields['ref'].label = "REF"
        self.fields['category'].label = "Категорія"
        self.fields['package_and_tests'].label = "Пакування та кількість тестів"
        self.fields['image'].label = "Картинка"
        self.fields['SMN_code'].label = "SMN код"
        self.fields['category'].empty_label = 'Виберіть категорію'


def _unique_name(form, message):
    name = form.cleaned_data['name']
    if form._meta.model.objects.filter(name__iexact=name).exclude(pk=form.instance.pk).exists():
        raise forms.ValidationError(message)
    return name


class NewCityForm(ModelForm):
    class Meta:
        model = City
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super(NewCityForm, self).__init__(*args, **kwargs)
        self.fields['name'].label = "Назва міста"

    def clean_name(self):
        return _unique_name(self, 'Таке місто вже є')


class NewCategoryForm(ModelForm):
    class Meta:
        model = Category
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super(NewCategoryForm, self).__init__(*args, **kwargs)
        self.fields['name'].label = "Назва категорії"

    def clean_name(self):
        return _unique_name(self, 'Така категорія вже є')


class CommentField(forms.CharField):
    """Багаторядковий коментар: довжина перевіряється вже після зведення переносів до одного символу."""
    def to_python(self, value):
        return super().to_python(clean_comment(value))


class OrderInCartForm(ModelForm):
    comment = CommentField(max_length=ORDER_COMMENT_MAX, required=False)
    dateToSend = forms.DateField(
        widget=forms.DateInput(attrs={'type': 'date', 'min': datetime.datetime.now(pytz.timezone('Europe/Kiev')).date()}),
        initial=None,
        required=False
    )

    class Meta:
        model = OrderInCart
        fields = ['comment', 'isComplete', 'dateToSend']

    def __init__(self, *args, **kwargs):
        super(OrderInCartForm, self).__init__(*args, **kwargs)
        self.fields['comment'].label = "Коментар"
        self.fields['isComplete'].label = "Підтверджено"
        self.fields['dateToSend'].label = "Дата, коли потрібно відправити замовлення (опційно)"


class PreOrderInClientCartForm(ModelForm):
    dateToSend = forms.DateField(widget=forms.DateInput(attrs={'type': 'date', 'min': datetime.datetime.now().date()}), initial=None, required=False)
    class Meta:
        model = OrderInCart
        fields = ['place', 'comment', 'isComplete', 'dateToSend']
    def __init__(self, *args, **kwargs):
        super(PreOrderInClientCartForm, self).__init__(*args, **kwargs)
        self.fields['place'].label = "Організація"
        self.fields['comment'].label = "Коментар"
        self.fields['isComplete'].label = "Підтверджено"
        self.fields['dateToSend'].label = "Дата, на коли формується поточне замовлення (опційно)"

    def clean_place(self):
        place = self.cleaned_data['place']
        if place:
            return place
        else:
            raise forms.ValidationError("Виберіть організацію!")

class OrderForm(forms.Form):
    order = forms.ModelChoiceField(queryset=Order.objects.filter(isComplete=False))

class CountInCartFieldForm(forms.Form):
    count = forms.IntegerField()

    # def clean_count(self):
    #     count = self.cleaned_data['count']
    #     if count > count.max_value:
    #         raise forms.ValidationError("Введена кількість більша за наявну!")
    #     else:
    #         return count

class PreOrderForm(forms.Form):
    order = forms.ModelChoiceField(queryset=PreOrder.objects.filter(isComplete=False))

class DeviceForm(ModelForm):
    class Meta:
        model = Device
        exclude = ['in_place', 'in_city']
        widgets = {'date_installed': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'})}

    def __init__(self, *args, **kwargs):
        super(DeviceForm, self).__init__(*args, **kwargs)
        self.fields['general_device'].queryset = GeneralDevice.objects.order_by('name')
        self.fields['image'].label = "Фото"
        self.fields['image'].widget.attrs['accept'] = 'image/*'
        self.fields['general_device'].label = "Прилад"
        self.fields['serial_number'].label = "Серійний номер"
        self.fields['date_installed'].label = "Дата інсталяції"


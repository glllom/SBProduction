from typing import Dict

from django import forms
from django.db.models import QuerySet

from apps.catalog.models import Front, ProductType, ProductFamily, Series, ProductModel, Material
from .models import Order, OrderItemsGroup, OrderItemsGroupCustomizer, OrderItem, OrderStatus


def handle_display_label(hw) -> str:
    """Returns common_name for a handle (falls back to name)."""
    return (getattr(hw, 'common_name', None) or '').strip() or hw.name


def frame_display_label(material: Material) -> str:
    """Returns 'common_name color' label for a frame Material."""
    base = (getattr(material, 'common_name', None) or '').strip() or material.name
    color = getattr(material, 'color', None)
    color_str = str(color).strip() if color else ''
    if color_str and color_str.lower() not in base.lower():
        return f'{base} {color_str}'
    return base


def deduplicate_handles_queryset(
        qs: QuerySet,
        selected_id: int | None = None,
) -> QuerySet:
    """Keeps one representative handle per common_name (preferring selected_id)."""
    chosen_by_key: dict[str, int] = {}
    for hw in qs.order_by('common_name', 'name', 'id'):
        key = handle_display_label(hw).lower()
        if key not in chosen_by_key or (selected_id is not None and hw.id == selected_id):
            chosen_by_key[key] = hw.id
    return qs.filter(id__in=chosen_by_key.values()).order_by('common_name', 'name', 'id')


def deduplicate_frames_queryset(
        qs: QuerySet[Material],
        selected_id: int | None = None,
) -> QuerySet[Material]:
    """Keeps one representative frame Material per (common_name, color) (preferring selected_id)."""
    has_color_fk = any(
        f.name == 'color' and f.is_relation for f in Material._meta.fields
    )
    source_qs = qs.select_related('color') if has_color_fk else qs

    chosen_by_key: dict[tuple[str, str], int] = {}
    for mat in source_qs.order_by('common_name', 'name', 'id'):
        base = ((getattr(mat, 'common_name', None) or '').strip() or mat.name).lower()
        color = getattr(mat, 'color', None)
        color_key = str(color).strip().lower() if color else ''
        key = (base, color_key)
        if key not in chosen_by_key or (selected_id is not None and mat.id == selected_id):
            chosen_by_key[key] = mat.id

    result_qs = qs.filter(id__in=chosen_by_key.values()).order_by('common_name', 'name', 'id')
    return result_qs.select_related('color') if has_color_fk else result_qs


class TooltipSelect(forms.Select):
    """
    Select widget that extracts description/help_text and finish_type from Model instances
    and adds them as data-attributes to each <option>.
    """

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex=subindex, attrs=attrs)
        instance = getattr(value, 'instance', None)
        if instance:
            # 1. Системный проброс типа отделки для Front
            if hasattr(instance, 'finish_type'):
                option['attrs']['data-finish-type'] = instance.finish_type

            # 2. Тултипы и описания
            desc = (
                    getattr(instance, 'description', None) or
                    getattr(instance, 'help_text', None) or
                    getattr(instance, 'par1_hint', None)
            )
            if desc:
                desc_str = str(desc).strip()
                if desc_str:
                    option['attrs']['data-description'] = desc_str
                    option['attrs']['title'] = desc_str
        return option


class TooltipRadioSelect(forms.RadioSelect):
    """
    RadioSelect widget that attaches descriptions to choices.
    """
    CHOICE_HELP = {
        'NO_PAINT': 'ללא צביעה במפעל (אספקה במצב גלם / סטנדרטי)',
        'MAIN_COLOR': 'צביעה לפי הגוון הראשי שנבחר בהזמנה',
        'SPECIAL_COLOR': 'הזנת קוד צבע מותאם אישית עבור פריטים אלו',
        'IN': 'פתיחת הדלת פנימה לתוך החדר',
        'OUT': 'פתיחת הדלת החוצה מהחדר',
        'LEFT': 'יד שמאל (L) - צירים בצד שמאל במבט מכיוון הפתיחה',
        'RIGHT': 'יד ימין (R) - צירים בצד ימין במבט מכיוון הפתיחה',
    }

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex=subindex, attrs=attrs)
        val_str = str(value)
        if val_str in self.CHOICE_HELP:
            desc = self.CHOICE_HELP[val_str]
            option['attrs']['data-description'] = desc
            option['attrs']['title'] = desc
        return option


class TooltipFormMixin:
    """
    Mixin that configures tooltip data attributes on fields with help_text or descriptions.
    """
    fields: Dict[str, forms.Field]

    def apply_tooltips(self):

        for field_name, field in self.fields.items():
            if field.help_text:
                ht = str(field.help_text).strip()
                if ht:
                    field.widget.attrs.setdefault('title', ht)
                    # For standard text inputs/textareas, data-bs-toggle tooltip works cleanly on hover
                    if not isinstance(field.widget, (forms.Select, forms.RadioSelect, forms.CheckboxInput)):
                        field.widget.attrs.setdefault('data-bs-toggle', 'tooltip')
                        field.widget.attrs.setdefault('data-bs-title', ht)
                        field.widget.attrs.setdefault('data-bs-placement', 'top')


class OrderItemForm(TooltipFormMixin, forms.ModelForm):
    instance: OrderItem

    class Meta:
        model = OrderItem
        fields = [
            'mark', 'place', 'width', 'width_bottom', 'height', 'wall',
            'direction', 'opening', 'bottom_correction', 'comment',
            'custom_lock_height', 'custom_hinge1', 'custom_hinge2',
            'custom_hinge3', 'custom_hinge4', 'custom_hinge5',
            'sketch'
        ]
        help_texts = {
            'mark': 'מספר סדורי של פרית',
            'place': 'מיקום התקנה',
            'width': 'רוחב פריט',
            'width_bottom': 'רוחב פריט',
            'height': 'גובה פריט',
            'wall': 'עובי קיר',
            'direction': '',
            'opening': '',
            'bottom_correction': 'חיתוך תחתון נוסף',
            'comment': 'הערה ספציפית לפריט זה',
            'custom_lock_height': 'גובה מנעול חריג',
            'custom_hinge1': 'גובה ציר 1 חריג',
            'custom_hinge2': 'גובה ציר 2 חריג',
            'custom_hinge3': 'גובה ציר 3 חריג',
            'custom_hinge4': 'גובה ציר 4 חריג',
            'custom_hinge5': 'גובה ציר 5 חריג',
            'sketch': 'קובץ שרטוט לפרט זה (PDF, JPEG, PNG)',
        }
        widgets = {
            'mark': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'סימון'}),
            'width': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'רוחב'}),
            'width_bottom': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'רוחב תחתון'}),
            'height': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'גובה'}),
            'wall': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'עובי קיר'}),
            'direction': TooltipSelect(attrs={'class': 'form-select'}),
            'opening': TooltipSelect(attrs={'class': 'form-select'}),
            'bottom_correction': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'רווח נוסף'}),
            'place': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'מיקום'}),
            'comment': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'הערה'}),
            'custom_lock_height': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'גובה מנעול'}),
            'custom_hinge1': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ציר 1'}),
            'custom_hinge2': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ציר 2'}),
            'custom_hinge3': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ציר 3'}),
            'custom_hinge4': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ציר 4'}),
            'custom_hinge5': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ציר 5'}),
            'sketch': forms.FileInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.apply_tooltips()

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data is None:
            cleaned_data = {}

        instance = self.instance
        if not instance or not instance.group or not instance.group.product:
            return cleaned_data

        product_family = instance.group.product.product_family

        # 1. Dimensions (width, height) - needed if it has_door OR has_frame
        if not (product_family.has_door or product_family.has_frame):
            # For Wall Cladding, dimensions might be optional or hidden
            pass
        else:
            if not cleaned_data.get('width'):
                self.add_error('width', 'רוחב נדרש עבור דגם זה')
            if not cleaned_data.get('height'):
                self.add_error('height', 'גובה נדרש עבור דגם זה')

        # 2. Wall thickness dependency
        if product_family.has_frame:
            if not cleaned_data.get('wall'):
                self.add_error('wall', 'עובי קיר נדרש עבור דגם זה')
        else:
            cleaned_data['wall'] = None

        # 3. Door parameters dependency
        if not product_family.has_door:
            # Clear door-only fields if they were somehow submitted
            cleaned_data['width_bottom'] = None
            cleaned_data['direction'] = None
            cleaned_data['opening'] = None
            cleaned_data['bottom_correction'] = None
            cleaned_data['custom_lock_height'] = None
            cleaned_data['custom_hinge1'] = None
            cleaned_data['custom_hinge2'] = None
            cleaned_data['custom_hinge3'] = None
            cleaned_data['custom_hinge4'] = None
            cleaned_data['custom_hinge5'] = None

        return cleaned_data


class OrderForm(TooltipFormMixin, forms.ModelForm):
    """
    Единая форма для создания и редактирования заказа.
    """

    class Meta:
        model = Order
        fields = [
            'order_number',
            'customer',
            'series',
            'front',
            'handle',
            'completion_date',
            'painting_completion_date',
            'color_panel_outside',
            'is_door_inside_different_color',
            'color_panel_inside',
            'is_frames_to_paint',
            'color_frames',
            'comments',
        ]

        help_texts = {
            'order_number': 'מספר הזמנה ייחודי במערכת (למשל ORD-2026-001)',
            'customer': 'שם הלקוח או הפרויקט',
            'series': 'סדרת הדלתות (פרופיל / מבנה)',
            'front': 'חזית או גימור הכנף',
            'handle': 'דגם ידית נבחר',
            'color_panel_outside': 'גוון צבע עבור כנפי הדלתות (צד חוץ / ברירת מחדל)',
            'is_door_inside_different_color': 'צבע שונה לצד פנימי של הדלת',
            'color_panel_inside': 'גוון צבע עבור כנפי הדלתות (צד פנים)',
            'is_frames_to_paint': 'האם לצבוע את המשקופים בצבע ייעודי',
            'color_frames': 'גוון צבע עבור המשקופים',
            'comments': 'הערות והנחיות מיוחדות להזמנה',
        }
        widgets = {
            'order_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'מספר הזמנה'}),
            'customer': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'שם הלקוח'}),
            'completion_date': forms.DateInput(
                format='%Y-%m-%d',
                attrs={'type': 'date', 'class': 'form-control form-control-sm', 'id': 'id_completion_date'},
            ),
            'painting_completion_date': forms.DateInput(
                format='%Y-%m-%d',
                attrs={'type': 'date', 'class': 'form-control form-control-sm', 'id': 'id_painting_completion_date'},
            ),
            'series': TooltipSelect(attrs={'class': 'form-select'}),
            'front': TooltipSelect(attrs={'class': 'form-select'}),
            'handle': TooltipSelect(attrs={'class': 'form-select'}),
            'color_panel_outside': forms.TextInput(attrs={
                'class': 'form-control form-control-sm',
                'placeholder': 'צבע כנף (חוץ / דו-צדדי)',
                'id': 'id_color_panel_outside'
            }),
            'is_door_inside_different_color': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
                'id': 'toggle-different-sides'
            }),
            'color_panel_inside': forms.TextInput(attrs={
                'class': 'form-control form-control-sm',
                'placeholder': 'צבע כנף פנים',
                'id': 'id_color_panel_inside'
            }),
            'is_frames_to_paint': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
                'id': 'toggle-paint-frames'
            }),
            'color_frames': forms.TextInput(attrs={
                'class': 'form-control form-control-sm',
                'placeholder': 'צבע משקופים',
                'id': 'id_color_frames'
            }),
            'comments': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'הערות להזמנה'}),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)

        is_admin = bool(
            self.user
            and (
                    getattr(self.user, 'is_superuser', False)
                    or getattr(self.user, 'is_admin_user', False)
                    or getattr(self.user, 'role', None) == 'ADMIN'
            )
        )
        is_editable = True

        if self.instance and self.instance.pk:
            # Non-admin users can edit only paint, handle, and comments once the order leaves pre-production statuses.
            if self.instance.status not in (OrderStatus.PENDING_APPROVAL, OrderStatus.NEW) and not is_admin:
                is_editable = False

            c_out = self.instance.color_panel_outside or ''
            c_in = self.instance.color_panel_inside or ''
            if c_in and c_in != c_out:
                self.initial['is_door_inside_different_color'] = True

        if not is_editable:
            for field_name in (
                    'order_number', 'customer', 'series', 'front',
                    'completion_date', 'painting_completion_date',
            ):
                if field_name in self.fields:
                    self.fields[field_name].disabled = True

        # Инициализация списка front по series
        series_id = None
        if 'series' in self.data:
            try:
                series_id = int(self.data.get('series'))
            except (ValueError, TypeError):
                series_id = None
        elif self.instance.pk and self.instance.series:
            series_id = self.instance.series_id

        if series_id:
            self.fields['front'].queryset = Front.objects.filter(series_id=series_id, active=True).order_by('name')
        else:
            self.fields['front'].queryset = Front.objects.none()

        # Deduplicate handles by common_name while preserving currently selected ID
        handle_field = self.fields.get('handle')
        if isinstance(handle_field, forms.ModelChoiceField) and handle_field.queryset is not None:
            raw_handle = self.data.get('handle') if self.data else None
            try:
                selected_handle_id = (
                    int(str(raw_handle))
                    if raw_handle
                    else (self.instance.handle_id if self.instance.pk else None)
                )
            except (ValueError, TypeError):
                selected_handle_id = self.instance.handle_id if self.instance.pk else None

            handle_field.queryset = deduplicate_handles_queryset(
                handle_field.queryset,
                selected_id=selected_handle_id,
            )
            handle_field.label_from_instance = handle_display_label
        self.apply_tooltips()

    def clean(self):
        cleaned_data = super().clean()
        front = cleaned_data.get('front')
        diff_sides = cleaned_data.get('is_door_inside_different_color')
        c_out = cleaned_data.get('color_panel_outside')

        finish_type = getattr(front, 'finish_type', Front.FinishType.PAINT) if front else Front.FinishType.PAINT

        if finish_type == Front.FinishType.NO_PAINT:
            cleaned_data['color_panel_outside'] = ''
            cleaned_data['color_panel_inside'] = ''
            cleaned_data['is_door_inside_different_color'] = False
        else:
            if not diff_sides:
                cleaned_data['color_panel_inside'] = c_out
                cleaned_data['is_door_inside_different_color'] = False

        # Если коробки не красятся, сбрасываем краску коробки
        if not cleaned_data.get('is_frames_to_paint'):
            cleaned_data['color_frames'] = ''
            cleaned_data['is_frames_to_paint'] = False

        return cleaned_data


class OrderItemsGroupForm(TooltipFormMixin, forms.ModelForm):
    instance: OrderItemsGroup
    product_type = forms.ModelChoiceField(
        queryset=ProductType.objects.filter(active=True),
        label='משפחת מוצרים',
        help_text='משפחת המוצרים (דלתות פנים, דלתות כניסה וכו\')',
        required=False,
        widget=TooltipSelect(attrs={'class': 'form-select'})
    )
    product_family = forms.ModelChoiceField(
        queryset=ProductFamily.objects.all(),
        label='דגם',
        help_text='דגם לפי משפחת מוצרים',
        required=False,
        widget=TooltipSelect(attrs={'class': 'form-select'})
    )

    class Meta:
        model = OrderItemsGroup
        fields = [
            'product_type', 'product_family', 'series', 'front',
            'basic_color_frames', 'quantity', 'product',
            'panel_paint_option', 'is_door_inside_different_color',
            'color_panel_outside', 'color_panel_inside',
            'frame_paint_option', 'color_frames',
            'is_split_installation',
            'comments'
        ]
        widgets = {
            'panel_paint_option': forms.Select(
                attrs={'class': 'form-select form-select-sm group-panel-option-select'}
            ),
            'frame_paint_option': forms.Select(
                attrs={'class': 'form-select form-select-sm group-frame-option-select'}
            ),
            'is_door_inside_different_color': forms.CheckboxInput(
                attrs={'class': 'form-check-input group-toggle-diff-sides'}
            ),
            'color_panel_outside': forms.TextInput(
                attrs={'class': 'form-control form-control-sm', 'placeholder': 'קוד צבע'}
            ),
            'color_panel_inside': forms.TextInput(
                attrs={'class': 'form-control form-control-sm', 'placeholder': 'קוד צבע פנים'}
            ),
            'color_frames': forms.TextInput(
                attrs={'class': 'form-control form-control-sm', 'placeholder': 'קוד צבע משקוף'}
            ),
            'comments': forms.Textarea(
                attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'הערות לקבוצה...'}
            ),
            'is_split_installation': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        self.order = kwargs.pop('order', None)
        self.user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)

        # Set initial values for product_type and product_family if product is set
        if self.instance.pk and self.instance.product:
            self.initial['product_family'] = self.instance.product.product_family
            self.initial['product_type'] = self.instance.product.product_family.product_type

        # Set default frame_paint_option based on order.is_frames_to_paint
        if not self.instance.pk and self.order:
            if self.order.is_frames_to_paint:
                self.initial['frame_paint_option'] = OrderItemsGroup.PaintOption.MAIN_COLOR
            else:
                self.initial['frame_paint_option'] = OrderItemsGroup.PaintOption.NO_PAINT

            # Default series from order
            if self.order.series:
                self.initial['series'] = self.order.series

        series_id = None
        series_val = self.data.get('series') if self.data else None
        if series_val:
            try:
                series_id = int(str(series_val))
            except (ValueError, TypeError):
                series_id = None
        elif self.instance.pk and self.instance.series:
            series_id = self.instance.series_id
        elif self.order and self.order.series_id:
            series_id = self.order.series_id

        front_field = self.fields.get('front')
        if isinstance(front_field, forms.ModelChoiceField):
            if series_id:
                front_field.queryset = Front.objects.filter(series_id=series_id, active=True).order_by('name')
            else:
                front_field.queryset = Front.objects.none()

        # Resolve product for frame color queryset
        product = None
        product_val = self.data.get('product') if self.data else None
        if product_val:
            try:
                product_id = int(str(product_val))
                product = ProductModel.objects.filter(id=product_id).first()
            except (ValueError, TypeError):
                product = None

        if not product and series_id:
            family_id = None
            family_val = self.data.get('product_family') if self.data else None
            if family_val:
                try:
                    family_id = int(str(family_val))
                except (ValueError, TypeError):
                    family_id = None
            elif self.instance.pk and self.instance.product_id:
                family_id = self.instance.product.product_family_id

            if family_id:
                product = ProductModel.objects.filter(series_id=series_id, product_family_id=family_id).first()

        if not product and self.instance.pk and self.instance.product:
            product = self.instance.product

        # Populate and deduplicate basic_color_frames by (common_name, color)
        basic_color_field = self.fields.get('basic_color_frames')
        if isinstance(basic_color_field, forms.ModelChoiceField):
            if product:
                frames_qs = product.available_frames
            elif series_id:
                series = Series.objects.filter(id=series_id).first()
                frames_qs = series.available_frames if series else Material.objects.none()
            else:
                frames_qs = Material.objects.none()

            if self.instance.pk and self.instance.basic_color_frames_id:
                extra_qs = Material.objects.filter(id=self.instance.basic_color_frames_id)
                frames_qs = (frames_qs | extra_qs).distinct()

            raw_frame = self.data.get('basic_color_frames') if self.data else None
            try:
                selected_frame_id = (
                    int(str(raw_frame))
                    if raw_frame
                    else (self.instance.basic_color_frames_id if self.instance.pk else None)
                )
            except (ValueError, TypeError):
                selected_frame_id = self.instance.basic_color_frames_id if self.instance.pk else None

            basic_color_field.queryset = deduplicate_frames_queryset(
                frames_qs,
                selected_id=selected_frame_id,
            )
            basic_color_field.label_from_instance = frame_display_label

        # Handle product_family queryset filtering if product_type is in data
        product_family_field = self.fields.get('product_family')
        if isinstance(product_family_field, forms.ModelChoiceField):
            product_type_val = self.data.get('product_type') if self.data else None
            if product_type_val:
                try:
                    type_id = int(str(product_type_val))
                    product_family_field.queryset = ProductFamily.objects.filter(
                        product_type_id=type_id
                    ).order_by('name')
                except (ValueError, TypeError):
                    product_family_field.queryset = ProductFamily.objects.none()
            elif self.instance.pk and self.instance.product:
                product_family_field.queryset = ProductFamily.objects.filter(
                    product_type=self.instance.product.product_family.product_type
                ).order_by('name')

        # Inheritance logic for front from order (if possible)
        if not self.instance.pk and self.order:
            front_field_obj = self.fields.get('front')
            if (
                    isinstance(front_field_obj, forms.ModelChoiceField)
                    and front_field_obj.queryset is not None
                    and self.order.front
                    and self.order.front in front_field_obj.queryset
            ):
                self.initial['front'] = self.order.front

        # --- RBAC Field Locking Logic ---
        if self.instance.pk:
            can_edit = self.instance.is_editable_by(self.user)
            if not can_edit:
                locked_fields = [
                    'product_type', 'product_family', 'series', 'front',
                    'basic_color_frames', 'quantity', 'product',
                    'is_split_installation',
                ]
                for f in locked_fields:
                    field = self.fields.get(f)
                    if field is not None:
                        field.disabled = True

                if not getattr(self.instance, 'is_panel_color_tbd', False):
                    for f in [
                        'panel_paint_option', 'is_door_inside_different_color',
                        'color_panel_outside', 'color_panel_inside'
                    ]:
                        field = self.fields.get(f)
                        if field is not None:
                            field.disabled = True

                if not getattr(self.instance, 'is_frame_color_tbd', False):
                    for f in ['frame_paint_option', 'color_frames']:
                        field = self.fields.get(f)
                        if field is not None:
                            field.disabled = True

        # --- Логика состояния тумблера is_split_installation ---
        split_field = self.fields.get('is_split_installation')
        if split_field:
            order_status = self.order.status if self.order else OrderStatus.NEW
            # Разрешено менять только в статусах NEW, PHASE1_PRODUCTION, PHASE1_READY
            can_use_split_phase = order_status in [
                OrderStatus.NEW,
                OrderStatus.PHASE1_PRODUCTION,
                OrderStatus.PHASE1_READY
            ]

            # Если статус заказа запрещает раздельный монтаж (заказ дальше по циклу) — жестко блокируем на сервере
            if not can_use_split_phase:
                split_field.disabled = True
                self.initial['is_split_installation'] = False
            else:
                # В остальных случаях разрешаем JS управлять состоянием
                split_field.disabled = False
                # Для новой пустой формы по умолчанию выключаем, пока не выбрана поддерживаемая модель
                if not self.instance.pk and not product:
                    self.initial['is_split_installation'] = False

        self.apply_tooltips()

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data is None:
            cleaned_data = {}

        if self.instance.pk:
            can_edit = self.instance.is_editable_by(self.user)
            if not can_edit:
                cleaned_data['product'] = self.instance.product
                cleaned_data['series'] = self.instance.series
                cleaned_data['front'] = self.instance.front
                cleaned_data['quantity'] = self.instance.quantity
                cleaned_data['basic_color_frames'] = self.instance.basic_color_frames
                cleaned_data['is_split_installation'] = self.instance.is_split_installation

                if not getattr(self.instance, 'is_panel_color_tbd', False):
                    cleaned_data['panel_paint_option'] = self.instance.panel_paint_option
                    cleaned_data['color_panel_outside'] = self.instance.color_panel_outside
                    cleaned_data['color_panel_inside'] = self.instance.color_panel_inside
                    cleaned_data['is_door_inside_different_color'] = self.instance.is_door_inside_different_color

                if not getattr(self.instance, 'is_frame_color_tbd', False):
                    cleaned_data['frame_paint_option'] = self.instance.frame_paint_option
                    cleaned_data['color_frames'] = self.instance.color_frames

        front = cleaned_data.get('front')
        finish_type = getattr(front, 'finish_type', Front.FinishType.PAINT) if front else Front.FinishType.PAINT

        if finish_type == Front.FinishType.NO_PAINT:
            cleaned_data['panel_paint_option'] = OrderItemsGroup.PaintOption.NO_PAINT
            cleaned_data['color_panel_outside'] = ''
            cleaned_data['color_panel_inside'] = ''
            cleaned_data['is_door_inside_different_color'] = False
        else:
            # Единая логика и для PAINT, и для FORMICA:
            # Сохраняем реальный выбор пользователя (MAIN_COLOR, SPECIAL_COLOR или NO_PAINT)
            panel_paint = cleaned_data.get('panel_paint_option')
            if panel_paint != OrderItemsGroup.PaintOption.SPECIAL_COLOR:
                # Если выбран главный цвет (MAIN_COLOR) или без отделки (NO_PAINT) —
                # очищаем локальные поля группы, значение подтянется из шапки заказа
                cleaned_data['color_panel_outside'] = ''
                cleaned_data['color_panel_inside'] = ''
                cleaned_data['is_door_inside_different_color'] = False
            else:
                if not cleaned_data.get('is_door_inside_different_color'):
                    cleaned_data['color_panel_inside'] = cleaned_data.get('color_panel_outside')

        # Нормализация покраски коробки
        frame_paint = cleaned_data.get('frame_paint_option')
        if frame_paint != OrderItemsGroup.PaintOption.SPECIAL_COLOR:
            cleaned_data['color_frames'] = ''

        return cleaned_data


class OrderItemsGroupCustomizerForm(TooltipFormMixin, forms.ModelForm):
    instance: OrderItemsGroupCustomizer

    class Meta:
        model = OrderItemsGroupCustomizer
        fields = ['customizer', 'par1', 'par2', 'par3', 'par4']
        help_texts = {
            'customizer': 'בחירת קסטומייזר מהקטלוג',
            'par1': 'ערך פרמטר 1',
            'par2': 'ערך פרמטר 2',
            'par3': 'ערך פרמטר 3',
            'par4': 'ערך פרמטר 4',
        }
        widgets = {
            'customizer': TooltipSelect(attrs={'class': 'form-select'}),
            'par1': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'פרמטר 1'}),
            'par2': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'פרמטר 2'}),
            'par3': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'פרמטר 3'}),
            'par4': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'פרמטר 4'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.apply_tooltips()

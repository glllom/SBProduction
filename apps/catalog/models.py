from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import models


def _matches_product_scope(scoped_obj, product_model) -> bool:
    """
    Check compatibility/availability using OR logic across scoping levels.
    Empty sets = globally compatible.
    """
    if not product_model:
        return True

    has_types = scoped_obj.product_types.exists()
    has_families = scoped_obj.product_families.exists()
    has_models = scoped_obj.product_models.exists()

    if not (has_types or has_families or has_models):
        return True

    if has_models:
        if scoped_obj.product_models.filter(id=product_model.id).exists():
            return True
        if product_model.parent_model and scoped_obj.product_models.filter(
                id=product_model.parent_model.id
        ).exists():
            return True

    if has_families and scoped_obj.product_families.filter(id=product_model.product_family_id).exists():
        return True
    if has_types and scoped_obj.product_types.filter(id=product_model.product_family.product_type_id).exists():
        return True

    return False


class PropertiesMixin(models.Model):
    """Shared JSON properties, physical traits, and SKU substitution logic for Material and Hardware."""

    properties = models.JSONField(
        'מאפיינים והחלפות (JSON)',
        default=dict,
        blank=True,
        help_text='לדוגמה: {"traits": ["no_rosette"], "lock_mode": "WC", "substitutes": {"outward": "sku_2"}}',
    )

    class Meta:
        abstract = True

    def get_prop(self, key: str, default=None):
        """Returns a top-level value from properties."""
        if not isinstance(self.properties, dict):
            return default
        return self.properties.get(key, default)

    def get_numeric_prop(self, key: str) -> float | None:
        """Safely extracts a numeric value from properties[key]."""
        raw = self.get_prop(key)
        if raw in (None, ''):
            return None
        try:
            return float(str(raw).strip().replace(',', '.'))
        except ValueError:
            return None

    def get_traits(self) -> list[str]:
        """Returns normalized physical trait codes from properties['traits']."""
        raw = self.get_prop('traits')
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            return []
        return [str(t).strip() for t in raw if str(t).strip()]

    def get_substitute_sku(self, condition: str) -> str | None:
        """Returns substitute SKU for the given condition from properties['substitutes']."""
        subs = self.get_prop('substitutes')
        if not isinstance(subs, dict) or not condition:
            return None
        raw = subs.get(condition)
        if raw is None:
            target = str(condition).strip().lower()
            for key, val in subs.items():
                if str(key).strip().lower() == target:
                    raw = val
                    break
        sku = str(raw).strip() if raw else ''
        return sku or None

    def validate_properties(self) -> None:
        """Validates properties JSON structure, traits list, and substitute SKUs."""
        if self.properties in (None, ''):
            self.properties = {}
            return
        if not isinstance(self.properties, dict):
            raise ValidationError({'properties': 'שדה המאפיינים חייב להיות אובייקט JSON.'})

        traits = self.properties.get('traits')
        if traits is not None and not (
                isinstance(traits, list) and all(isinstance(t, str) and t.strip() for t in traits)
        ):
            raise ValidationError({'properties': 'המפתח "traits" חייב להיות רשימת מחרוזות לא ריקות.'})

        subs = self.properties.get('substitutes')
        if subs is None:
            return
        if not isinstance(subs, dict):
            raise ValidationError({'properties': 'המפתח "substitutes" חייב להיות אובייקט JSON.'})

        target_skus: dict[str, str] = {}
        for key, val in subs.items():
            key_clean = str(key or '').strip()
            if not key_clean:
                raise ValidationError({'properties': 'מפתח בתנאי החלפה לא יכול להיות ריק.'})
            if not isinstance(val, str) or not val.strip():
                raise ValidationError({'properties': f'הערך עבור "{key_clean}" חייב להיות מק"ט (מחרוזת לא ריקה).'})
            sku = val.strip()
            if self.sku and sku == self.sku.strip():
                raise ValidationError({'properties': f'פריט לא יכול להפנות לעצמו תחת "{key_clean}".'})
            target_skus[key_clean] = sku

        if target_skus:
            existing = set(
                type(self).objects.filter(sku__in=set(target_skus.values())).values_list('sku', flat=True)
            )
            missing = [f'{k} -> {sku}' for k, sku in target_skus.items() if sku not in existing]
            if missing:
                raise ValidationError({'properties': f'מק"טים חלופיים לא נמצאו בקטלוג: {", ".join(missing)}'})


# ==========================================
# 1. HIERARCHY: ProductType -> ProductFamily
# ==========================================

class ProductType(models.Model):
    code = models.CharField('קוד', max_length=32, unique=True)
    name = models.CharField('שם', max_length=100, unique=True)
    description = models.TextField('תיאור', blank=True)
    active = models.BooleanField('פעיל', default=True)

    class Meta:
        verbose_name = 'משפחת מוצרים'
        verbose_name_plural = 'משפחות מוצרים'

    def __str__(self):
        return self.name


class ProductFamily(models.Model):
    class AllowedDirection(models.TextChoices):
        BOTH = 'BOTH', 'דו-כיווני (פנימה / החוצה)'
        IN_ONLY = 'IN_ONLY', 'פתיחה פנימה בלבד'
        OUT_ONLY = 'OUT_ONLY', 'פתיחה החוצה בלבד'

    product_type = models.ForeignKey(
        ProductType,
        on_delete=models.PROTECT,
        related_name='families',
        verbose_name='משפחת מוצרים',
    )
    name = models.CharField('שם', max_length=100)
    code = models.CharField('קוד', max_length=32, unique=True)
    description = models.TextField('תיאור', blank=True)
    active = models.BooleanField('פעיל', default=True)
    supports_split_installation = models.BooleanField('ניתן להתקין בשני שלבים', default=False)
    has_handle = models.BooleanField('ידית', default=True)
    has_door = models.BooleanField('יש דלת', default=True)
    has_frame = models.BooleanField('יש משקוף', default=True)

    allowed_direction = models.CharField(
        'כיוון פתיחה מותר',
        max_length=10,
        choices=AllowedDirection.choices,
        default=AllowedDirection.BOTH,
        help_text='מגביל את כיוון הפתיחה המותר של הדלת לדגם זה',
    )

    class Meta:
        verbose_name = 'דגם'
        verbose_name_plural = 'דגמים'
        unique_together = ('product_type', 'name')

    def __str__(self):
        return f"{self.product_type.name} -> {self.name}"


# ==========================================
# 2. SERIES & FRONTS
# ==========================================

class Series(models.Model):
    code = models.CharField('קוד', max_length=32, unique=True)
    name = models.CharField('שם', max_length=100, unique=True)
    description = models.TextField('תיאור', blank=True)
    active = models.BooleanField('פעיל', default=True)

    class Meta:
        verbose_name = 'סדרה'
        verbose_name_plural = 'סדרות'

    def __str__(self):
        return self.name

    @property
    def available_frames(self):
        products = self.products.all()

        frames = Material.objects.filter(
            id__in=products.filter(bom__frame__isnull=False).values_list('bom__frame_id', flat=True)
        )
        common_names = frames.exclude(common_name='').values_list('common_name', flat=True).distinct()

        material_ids = set(frames.values_list('id', flat=True))
        if common_names:
            c_mats = Material.objects.filter(
                common_name__in=common_names
            ).values_list('id', flat=True)
            material_ids.update(c_mats)

        if material_ids:
            return Material.objects.filter(id__in=material_ids).order_by('name')
        return Material.objects.none()


class Front(models.Model):
    class FinishType(models.TextChoices):
        PAINT = 'PAINT', 'יש צבע (צביעה בתנור)'
        NO_PAINT = 'NO_PAINT', 'ללא צבע (בסיס / גלם)'
        FORMICA = 'FORMICA', 'פורמייקה (HPL)'

    series = models.ForeignKey(
        Series,
        on_delete=models.CASCADE,
        related_name='fronts',
        verbose_name='סדרה',
    )
    name = models.CharField('שם', max_length=100)
    code = models.CharField('קוד/SKU', max_length=50, blank=True)
    description = models.TextField('תיאור', blank=True)
    active = models.BooleanField('פעיל', default=True)

    finish_type = models.CharField(
        'סוג גימור',
        max_length=20,
        choices=FinishType.choices,
        default=FinishType.PAINT,
    )

    class Meta:
        verbose_name = 'חזית'
        verbose_name_plural = 'חזיתות'
        unique_together = ('series', 'name')

    def __str__(self):
        return self.name


class Color(models.Model):
    name = models.CharField('שם', max_length=100)
    code = models.CharField('קוד/גוון', max_length=50, blank=True)
    description = models.TextField('תיאור', blank=True)
    active = models.BooleanField('פעיל', default=True)

    class Meta:
        verbose_name = 'צבע משקוף'
        verbose_name_plural = 'צבעי משקופים'
        ordering = ['id']

    def __str__(self):
        return f"{self.name}"


# ==========================================
# 3. HARDWARE & MATERIALS
# ==========================================

class Hardware(PropertiesMixin):
    """
    General hardware components (locks, hinges, etc.)
    """

    class HardwareRole(models.TextChoices):
        LOCK = 'LOCK', 'מנעול'
        CYLINDER = 'CYLINDER', 'צילינדר'
        HANDLE = 'HANDLE', 'ידית'
        HINGE = 'HINGE', 'ציר'
        OTHER = 'OTHER', 'פרזול משלים / אביזרים'

    class RuleTag(models.TextChoices):
        STANDARD = 'STANDARD', 'רגיל (לפי יחידות)'
        MATCH_LEAF_WIDTH = 'MATCH_LEAF_WIDTH', 'התאמת מידה לפי רוחב כנף (length_cm = אורך בס"מ)'
        MATCH_LEAF_HEIGHT = 'MATCH_LEAF_HEIGHT', 'התאמת מידה לפי גובה כנף (length_cm = אורך בס"מ)'
        HEIGHT_METERS = 'HEIGHT_METERS', 'התאמת מידה לפי גובה (עיגול ל-0.5 מ׳)'
        PERIMETER_METERS = 'PERIMETER_METERS', 'חישוב מטראז׳ היקף (אטמים / גומי)'
        ONLY_IF_PANEL_PAINTED = 'ONLY_IF_PANEL_PAINTED', 'רק אם הכנף צבועה'
        ONLY_IF_FRAME_PAINTED = 'ONLY_IF_FRAME_PAINTED', 'רק אם המשקוף צבוע'
        ONLY_IF_HAS_FRAME = 'ONLY_IF_HAS_FRAME', 'רק אם יש משקוף'
        BUNDLE = 'BUNDLE', 'ערכה וירטואלית (כמות מ-qty, ללא תנאי)'
        CONDITIONAL_BUNDLE = 'CONDITIONAL_BUNDLE', 'סט וירטואלי (לפי חוקי צביעה של הרכיבים)'

    name = models.CharField('שם', max_length=255)
    role = models.CharField(
        'סוג פרזול',
        max_length=20,
        choices=HardwareRole.choices,
        default=HardwareRole.OTHER,
        db_index=True,
    )
    sku = models.CharField('מק"ט', max_length=100, unique=True)
    description = models.TextField('תיאור', blank=True)
    is_warehouse_item = models.BooleanField(
        'ניפוק מהמחסן',
        default=True,
        help_text='האם פריט זה מופיע בתעודת הניפוק של המחסן',
    )

    active = models.BooleanField('פעיל', default=True)
    product_types = models.ManyToManyField(
        ProductType,
        blank=True,
        related_name='hardware_items',
        verbose_name='משפחות מוצרים',
    )
    product_families = models.ManyToManyField(
        ProductFamily,
        blank=True,
        related_name='hardware_items',
        verbose_name='דגמים',
    )
    product_models = models.ManyToManyField(
        'ProductModel',
        blank=True,
        related_name='hardware_items',
        verbose_name='תתי-דגמים',
    )
    components = models.ManyToManyField(
        'self',
        blank=True,
        symmetrical=False,
        related_name='assembled_in',
        verbose_name='רכיבים',
        help_text='הרכיבים שמרכיבים הרכבה זו',
    )

    common_name = models.CharField(
        'שם קבוצה',
        max_length=255,
        blank=True,
        default='',
        db_index=True,
        help_text='מזהה משותף לרכיבים דומים (למשל: סוג אטם, כיסויי ציר)',
    )
    color = models.ForeignKey(
        'Color',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hardware_items',
        verbose_name='גוון / צבע',
    )

    rule_tag = models.CharField(
        'כלל חישוב למחסן',
        max_length=32,
        choices=RuleTag.choices,
        default=RuleTag.STANDARD,
        db_index=True,
    )

    class Meta:
        verbose_name = 'פרזול'
        verbose_name_plural = 'פרזול'

    @property
    def code(self):
        return self.sku

    def __str__(self):
        return f"{self.name} ({self.sku})"

    def is_compatible_with(self, product_model):
        return _matches_product_scope(self, product_model)

    def clean(self):
        super().clean()
        self.validate_properties()


class Material(PropertiesMixin):
    name = models.CharField('שם', max_length=255)
    common_name = models.CharField('שם רגיל', max_length=255, blank=True, default='')

    sku = models.CharField('מק"ט', max_length=100, unique=True)
    material_type = models.CharField('סוג חומר', max_length=20)

    thickness = models.DecimalField('עובי, ס"מ', max_digits=5, decimal_places=2, null=True, blank=True)
    length = models.DecimalField('אורך סטנדרטי, ס"מ', max_digits=7, decimal_places=2, null=True, blank=True)
    width = models.DecimalField('רוחב סטנדרטי, ס"מ', max_digits=7, decimal_places=2, null=True, blank=True)
    color = models.ForeignKey(
        Color,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='materials',
        verbose_name='גוון / צבע',
    )
    unit_of_measure = models.CharField('יחידת מידה', max_length=20, default='pcs')

    class Meta:
        verbose_name = 'חומר'
        verbose_name_plural = 'חומרים'

    def __str__(self):
        return f"{self.name}"

    def clean(self):
        super().clean()
        self.validate_properties()


# ==========================================
# 4. PRODUCT & BILL OF MATERIALS (BOM)
# ==========================================

class ProductModel(models.Model):
    """
    Product master definition.
    Represents a unique intersection of ProductFamily x Series.
    Core catalog identity. Technological details are stored in apps.production.ProductTechnicalData.
    """

    code = models.CharField('מק"ט', max_length=100, unique=True)
    name = models.CharField('שם', max_length=255)
    description = models.TextField('תיאור', blank=True)
    active = models.BooleanField('פעיל', default=True)

    product_family = models.ForeignKey(
        ProductFamily,
        on_delete=models.PROTECT,
        related_name='products',
        verbose_name='דגם',
    )
    series = models.ForeignKey(
        Series,
        on_delete=models.PROTECT,
        related_name='products',
        verbose_name='סדרה',
    )

    parent_model = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='derived_models',
        verbose_name='תת-דגם אב',
    )
    required_customizers = models.ManyToManyField(
        'Customizer',
        blank=True,
        related_name='required_for_products',
        verbose_name='קסטומייזרים חובה',
    )

    class Meta:
        verbose_name = 'תת-דגם'
        verbose_name_plural = 'תתי-דגמים'
        unique_together = ('product_family', 'series')

    def __str__(self):
        return f"[{self.code}] {self.name} ({self.product_family.name} / {self.series.name})"

    @property
    def has_door(self) -> bool:
        return self.product_family.has_door

    @property
    def has_frame(self) -> bool:
        return self.product_family.has_frame

    @property
    def effective_bom(self):
        """
        Returns the BOM for this model. If not defined, attempts to return the effective BOM
        from the parent model.
        """
        try:
            return self.bom
        except ObjectDoesNotExist:
            if self.parent_model:
                return self.parent_model.effective_bom
            return None

    @property
    def all_production_stations(self):
        """
        Returns all production stations applicable to this product,
        considering inheritance: Type -> Family -> Series -> Model override.
        """
        from apps.engineering.models import ProductionRoute
        return ProductionRoute.get_stations_for_product(self)

    @property
    def available_frames(self):
        if not self.has_frame:
            return Material.objects.none()

        bom = self.effective_bom
        if not bom:
            return Material.objects.none()

        if bom.frame and bom.frame.common_name:
            return Material.objects.filter(common_name=bom.frame.common_name).order_by('name')

        if bom.frame:
            return Material.objects.filter(id=bom.frame.id)

        return Material.objects.none()

    def get_required_customizers(self):
        direct_ids = set()
        if self.pk:
            direct_ids.update(
                self.required_customizers.filter(active=True).values_list('id', flat=True)
            )
        if self.parent_model_id:
            direct_ids.update(
                self.parent_model.required_customizers.filter(active=True).values_list('id', flat=True)
            )
        if not direct_ids:
            return Customizer.objects.none()
        return Customizer.objects.filter(id__in=direct_ids, active=True).distinct()


class Customizer(models.Model):
    # --- Main identifiers ---
    code = models.CharField(
        max_length=50,
        unique=True,
        db_index=True,
        verbose_name='קוד / מק"ט קסטומייזר',
        help_text='קוד ייחודי לחיפוש מהיר',
    )
    name = models.CharField(max_length=255, verbose_name='שם')
    description = models.TextField(blank=True, null=True, verbose_name='תיאור')
    active = models.BooleanField(default=True, verbose_name='פעיל', db_index=True)

    hidden_in_sales = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name='מוסתר במכירות (טכני)',
        help_text='אם מסומן, הקסטומייזר לא יופיע בחיפוש בהזמנה (משמש כתחליף טכני לפתיחה החוצה)',
    )
    outward_replacement = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inward_originals',
        verbose_name='תחליף לפתיחה החוצה (OUT)',
        help_text='קסטומייזר שיחליף את הנוכחי אוטומטית עבור דלתות הנפתחות החוצה',
    )

    # --- Catalog hierarchy link (Optional / Nullable) ---
    product_types = models.ManyToManyField(
        'ProductType',
        blank=True,
        related_name='customizers',
        verbose_name='משפחות מוצרים',
    )
    product_families = models.ManyToManyField(
        'ProductFamily',
        blank=True,
        related_name='customizers',
        verbose_name='דגמים',
    )
    product_models = models.ManyToManyField(
        'ProductModel',
        blank=True,
        related_name='customizers',
        verbose_name='תתי-דגמים',
    )

    hardware = models.ForeignKey(
        Hardware,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='customizers',
        verbose_name='פרזול',
        help_text='קישור ישיר לפריט במחסן להזמנה אוטומטית',
    )

    # --- Engine/Pipeline settings (Strategy & Chain of Responsibility) ---
    tag = models.CharField(
        max_length=100,
        db_index=True,
        verbose_name='תג / אלגוריתם',
        help_text='תגיות מופרדות בפסיקים לקביעת דוחות, מדבקות ותנאי החלפה',
    )
    plugin_code = models.CharField(
        max_length=64,
        blank=True,
        default='',
        db_index=True,
        verbose_name='פלאגין עיבוד (Plugin)',
        help_text='לוגיקה מיוחדת לקסטומייזר (השאירו ריק עבור התנהגות רגילה של המערכת).',
    )

    bom_overrides = models.JSONField(
        default=dict,
        blank=True,
        verbose_name='דריסות BOM',
        help_text='JSON בפורמט: {"materials": {"filling": "SKU", "covering": ""}, "pictograms": {"filling_preset": "שם פריסט"}}. מחרוזת ריקה "" מסירה את החומר.',
    )

    # --- Parameters 1..5 (Labels, Required Flags, Default Values, Hints) ---
    par1_label = models.CharField(max_length=100, blank=True, null=True, verbose_name='פרמטר 1: תווית')
    par1_required = models.BooleanField(default=False, verbose_name='פרמטר 1: שדה חובה')
    par1_value = models.CharField(max_length=255, blank=True, null=True, verbose_name='פרמטר 1: ערך ברירת מחדל')
    par1_hint = models.CharField(max_length=255, blank=True, null=True, verbose_name='פרמטר 1: רמז')

    par2_label = models.CharField(max_length=100, blank=True, null=True, verbose_name='פרמטר 2: תווית')
    par2_required = models.BooleanField(default=False, verbose_name='פרמטר 2: שדה חובה')
    par2_value = models.CharField(max_length=255, blank=True, null=True, verbose_name='פרמטר 2: ערך ברירת מחדל')
    par2_hint = models.CharField(max_length=255, blank=True, null=True, verbose_name='פרמטר 2: רמז')

    par3_label = models.CharField(max_length=100, blank=True, null=True, verbose_name='פרמטר 3: תווית')
    par3_required = models.BooleanField(default=False, verbose_name='פרמטר 3: שדה חובה')
    par3_value = models.CharField(max_length=255, blank=True, null=True, verbose_name='פרמטר 3: ערך ברירת מחדל')
    par3_hint = models.CharField(max_length=255, blank=True, null=True, verbose_name='פרמטר 3: רמז')

    par4_label = models.CharField(max_length=100, blank=True, null=True, verbose_name='פרמטר 4: תווית')
    par4_required = models.BooleanField(default=False, verbose_name='פרמטר 4: שדה חובה')
    par4_value = models.CharField(max_length=255, blank=True, null=True, verbose_name='פרמטר 4: ערך ברירת מחדל')
    par4_hint = models.CharField(max_length=255, blank=True, null=True, verbose_name='פרמטר 4: רמז')

    par5_label = models.CharField(max_length=100, blank=True, null=True, verbose_name='פרמטר 5: תווית')
    par5_required = models.BooleanField(default=False, verbose_name='פרמטר 5: שדה חובה')
    par5_value = models.CharField(max_length=255, blank=True, null=True, verbose_name='פרמטר 5: ערך ברירת מחדל')
    par5_hint = models.CharField(max_length=255, blank=True, null=True, verbose_name='פרמטר 5: רמז')

    par1_options = models.TextField(blank=True, null=True, verbose_name='פרמטר 1: אפשרויות', help_text='')
    par2_options = models.TextField(blank=True, null=True, verbose_name='פרמטר 2: אפשרויות', help_text='')
    par3_options = models.TextField(blank=True, null=True, verbose_name='פרמטר 3: אפשרויות', help_text='')
    par4_options = models.TextField(blank=True, null=True, verbose_name='פרמטר 4: אפשרויות', help_text='')
    par5_options = models.TextField(blank=True, null=True, verbose_name='פרמטר 5: אפשרויות', help_text='')

    class Meta:
        db_table = 'customizers'
        verbose_name = 'קסטומייזר / אפשרות'
        verbose_name_plural = 'קסטומייזרים / אפשרויות'
        ordering = ['tag', 'code']

    def __str__(self):
        return f"[{self.code}] {self.name}"

    def get_parameter_options(self, par_number):
        """
        Parses the raw comma-separated option string into a structured list of key-value tuples.
        """
        field_name = f"par{par_number}_options"
        options_str = getattr(self, field_name, '') or ''
        if not options_str:
            return []

        result = []
        for item in options_str.split(','):
            item = item.strip()
            if not item:
                continue
            parts = item.split(':', 1)
            key = parts[0].strip()
            label = parts[1].strip() if len(parts) > 1 else key
            result.append((key, label))
        return result

    def get_filtered_parameter_options(self, par_number, product_model):
        """
        Returns options for the given parameter, filtering SKU items by product model compatibility.
        """
        options = self.get_parameter_options(par_number)
        if not product_model:
            return options

        filtered = []
        sku_keys = [key for key, _ in options if key.upper().startswith('SKU=')]
        sku_values = [key.split('=', 1)[1].strip() for key in sku_keys]

        hardware_map = {h.sku: h for h in Hardware.objects.filter(sku__in=sku_values)}

        for key, label in options:
            if key.upper().startswith('SKU='):
                sku = key.split('=', 1)[1].strip()
                hw = hardware_map.get(sku)
                if hw:
                    if hw.is_compatible_with(product_model):
                        filtered.append((key, label))
                else:
                    filtered.append((key, label))
            else:
                filtered.append((key, label))
        return filtered

    def is_available_for(self, product_model):
        return _matches_product_scope(self, product_model)

    def clean(self):
        super().clean()
        errors = {}

        if self.outward_replacement_id and self.outward_replacement_id == self.id:
            errors['outward_replacement'] = 'קסטומייזר לא יכול להפנות לעצמו כתחליף.'

        skus_to_check = set()
        field_to_skus = {}

        for i in range(1, 6):
            field_name = f"par{i}_options"
            options = self.get_parameter_options(i)
            if not options:
                continue

            field_skus = []
            for key, _ in options:
                if key.upper().startswith('SKU='):
                    try:
                        raw_sku = key.split('=', 1)[1].strip()
                        field_skus.append(raw_sku)
                        skus_to_check.add(raw_sku)
                    except IndexError:
                        pass

            field_to_skus[field_name] = field_skus

        if skus_to_check:
            existing_skus = set(
                Hardware.objects.filter(sku__in=skus_to_check).values_list('sku', flat=True)
            )
            for field_name, field_skus in field_to_skus.items():
                invalid_skus = [sku for sku in field_skus if sku not in existing_skus]
                if invalid_skus:
                    errors[field_name] = f'מק"טי פרזול לא נמצאו בקטלוג: {", ".join(invalid_skus)}'
        if errors:
            raise ValidationError(errors)

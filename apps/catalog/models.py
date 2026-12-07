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


class SubstitutesMixin:
    """Общая логика поиска и валидации JSON-подмен по SKU для Material и Hardware."""

    def get_substitute_sku(self, condition: str) -> str | None:
        """Возвращает SKU подменного элемента для заданного ключа (или None)."""
        if not isinstance(self.substitutes, dict) or not condition:
            return None
        raw = self.substitutes.get(condition)
        if raw is None:
            target = str(condition).strip().lower()
            for key, val in self.substitutes.items():
                if str(key).strip().lower() == target:
                    raw = val
                    break
        sku = str(raw).strip() if raw else ''
        return sku or None

    def validate_substitutes(self) -> None:
        if self.substitutes in (None, ''):
            self.substitutes = {}
            return
        if not isinstance(self.substitutes, dict):
            raise ValidationError({'substitutes': 'שדה החלופות חייב להיות אובייקט JSON.'})

        target_skus: dict[str, str] = {}
        for key, val in self.substitutes.items():
            key_clean = str(key or '').strip()
            if not key_clean:
                raise ValidationError({'substitutes': 'מפתח בתנאי החלפה לא יכול להיות ריק.'})
            if not isinstance(val, str) or not val.strip():
                raise ValidationError({'substitutes': f'הערך עבור "{key_clean}" חייב להיות מק"ט (מחרוזת לא ריקה).'})
            sku = val.strip()
            if self.sku and sku == self.sku.strip():
                raise ValidationError({'substitutes': f'פריט לא יכול להפנות לעצמו תחת "{key_clean}".'})
            target_skus[key_clean] = sku

        if target_skus:
            existing = set(
                type(self).objects.filter(sku__in=set(target_skus.values())).values_list('sku', flat=True)
            )
            missing = [f'{k} -> {sku}' for k, sku in target_skus.items() if sku not in existing]
            if missing:
                raise ValidationError({'substitutes': f'מק"טים חלופיים לא נמצאו בקטלוג: {", ".join(missing)}'})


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
        verbose_name='משפחת מוצרים'
    )
    name = models.CharField('שם', max_length=100)
    code = models.CharField('קוד', max_length=32, unique=True)
    description = models.TextField('תיאור', blank=True)
    active = models.BooleanField('פעיל', default=True)
    supports_split_installation = models.BooleanField('ניתן להתקין בשני שלבים', default=False)
    default_value_for_frame = models.CharField('עובי משקוף ברירת מחדל', max_length=255, blank=True, default='')
    has_handle = models.BooleanField('ידית', default=True)
    has_door = models.BooleanField('יש דלת', default=True)
    has_frame = models.BooleanField('יש משקוף', default=True)

    thickness = models.FloatField('עובי', default=0.0)
    allowed_direction = models.CharField(
        "כיוון פתיחה מותר",
        max_length=10,
        choices=AllowedDirection.choices,
        default=AllowedDirection.BOTH,
        help_text="מגביל את כיוון הפתיחה המותר של הדלת לדגם זה",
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
        verbose_name='סדרה'
    )
    name = models.CharField('שם', max_length=100)
    code = models.CharField('קוד/SKU', max_length=50, blank=True)
    description = models.TextField('תיאור', blank=True)
    active = models.BooleanField('פעיל', default=True)

    finish_type = models.CharField(
        'סוג גימור',
        max_length=20,
        choices=FinishType.choices,
        default=FinishType.PAINT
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

class Hardware(SubstitutesMixin, models.Model):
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
        MATCH_LEAF_WIDTH = 'MATCH_LEAF_WIDTH', 'התאמת מידה לפי רוחב כנף (par1 = אורך בס"מ)'
        MATCH_LEAF_HEIGHT = 'MATCH_LEAF_HEIGHT', 'התאמת מידה לפי גובה כנף (par1 = אורך בס"מ)'
        HEIGHT_METERS = 'HEIGHT_METERS', 'התאמת מידה לפי גובה (עיגול ל-0.5 מ׳)'
        PERIMETER_METERS = 'PERIMETER_METERS', 'חישוב מטראז׳ היקף (אטמים / גומי)'
        ONLY_IF_PANEL_PAINTED = 'ONLY_IF_PANEL_PAINTED', 'רק אם הכנף צבועה'
        ONLY_IF_FRAME_PAINTED = 'ONLY_IF_FRAME_PAINTED', 'רק אם המשקוף צבוע'
        ONLY_IF_HAS_FRAME = 'ONLY_IF_HAS_FRAME', 'רק אם יש משקוף'
        BUNDLE = 'BUNDLE', 'ערכה וירטואלית (כמות מ-par1, ללא תנאי)'
        CONDITIONAL_BUNDLE = 'CONDITIONAL_BUNDLE', 'סט וירטואלי (לפי חוקי צביעה של הרכיבים)'

    name = models.CharField('שם', max_length=255)
    role = models.CharField(
        'סוג פרזול',
        max_length=20,
        choices=HardwareRole.choices,
        default=HardwareRole.OTHER,
        db_index=True
    )
    sku = models.CharField('מק"ט', max_length=100, unique=True)
    substitutes = models.JSONField(
        'פרזול חלופי (JSON)',
        default=dict,
        blank=True,
        help_text='מילון תנאי → מק"ט חלופי. דוגמה: {"door_closer": "hrdw_hinge_heavy", "double_door": "hrdw_cyl_dbl"}',
    )
    price = models.DecimalField('מחיר', max_digits=10, decimal_places=2, default=0)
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
        related_name="hardware_items",
        verbose_name="משפחות מוצרים",
    )
    product_families = models.ManyToManyField(
        ProductFamily,
        blank=True,
        related_name="hardware_items",
        verbose_name="דגמים",
    )
    product_models = models.ManyToManyField(
        "ProductModel",
        blank=True,
        related_name="hardware_items",
        verbose_name="תתי-דגמים",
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
        help_text='מזהה משותף לרכיבים דומים (למשל: סוג אטם, כיסויי ציר)'
    )
    color = models.ForeignKey(
        'Color',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hardware_items',
        verbose_name='גוון / צבע'
    )
    machining_feature = models.ForeignKey(
        'MachiningFeature',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hardware_items',
        verbose_name='מאפיין עיבוד מיוחד'
    )

    rule_tag = models.CharField(
        'כלל חישוב למחסן',
        max_length=32,
        choices=RuleTag.choices,
        default=RuleTag.STANDARD,
        db_index=True
    )

    # --- Метаданные (3 универсальных параметра с запасом) ---
    par1_label = models.CharField('שם פרמטר 1', max_length=100, blank=True, default='')
    par1_value = models.CharField('ערך פרמטר 1', max_length=255, blank=True, default='')
    par1_desc = models.CharField('תיאור פרמטר 1', max_length=255, blank=True, default='')

    par2_label = models.CharField('שם פרמטר 2', max_length=100, blank=True, default='')
    par2_value = models.CharField('ערך פרמטר 2', max_length=255, blank=True, default='')
    par2_desc = models.CharField('תיאור פרמטר 2', max_length=255, blank=True, default='')

    par3_label = models.CharField('שם פרמטר 3', max_length=100, blank=True, default='')
    par3_value = models.CharField('ערך פרמטר 3', max_length=255, blank=True, default='')
    par3_desc = models.CharField('תיאור פרמטר 3', max_length=255, blank=True, default='')

    class Meta:
        verbose_name = 'פרזול'
        verbose_name_plural = 'פרזול'

    @property
    def code(self):
        return self.sku

    def get_numeric_par(self, index: int = 1) -> float | None:
        """Безопасно извлекает числовое значение из par1_value..par3_value."""
        raw = getattr(self, f'par{index}_value', '') or ''
        cleaned = str(raw).strip().replace(',', '.')
        if not cleaned:
            return None
        try:
            return float(cleaned)
        except ValueError:
            return None

    def __str__(self):
        return f"{self.name} ({self.sku})"

    def is_compatible_with(self, product_model):
        return _matches_product_scope(self, product_model)

    def clean(self):
        super().clean()
        self.validate_substitutes()


class MachiningFeature(models.Model):
    code = models.SlugField(unique=True, verbose_name='קוד')
    name = models.CharField(max_length=100, verbose_name='מאפיין עיבוד')
    affects_role = models.CharField(
        max_length=20,
        choices=Hardware.HardwareRole.choices,
        verbose_name='משפיע על מקרו של',
    )

    class Meta:
        verbose_name = 'מאפיין עיבוד מיוחד'
        verbose_name_plural = 'מאפייני עיבוד מיוחדים'

    def __str__(self):
        return f"{self.name} ({self.get_affects_role_display()})"


class Material(SubstitutesMixin, models.Model):
    name = models.CharField('שם', max_length=255)
    common_name = models.CharField('שם רגיל', max_length=255, blank=True, default='')

    substitutes = models.JSONField(
        'חומרים חלופיים (JSON)',
        default=dict,
        blank=True,
        help_text='מילון תנאי → מק"ט חלופי. דוגמה: {"outward": "pfl44", "double_door": "edge_beech_hidden_1_7"}',
    )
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
    price_per_unit = models.DecimalField('מחיר ליחידה', max_digits=10, decimal_places=2, default=0)
    unit_of_measure = models.CharField('יחידת מידה', max_length=20, default='pcs')

    class Meta:
        verbose_name = 'חומר'
        verbose_name_plural = 'חומרים'

    def __str__(self):
        return f"{self.name}"

    def clean(self):
        super().clean()
        self.validate_substitutes()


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
        verbose_name='דגם'
    )
    series = models.ForeignKey(
        Series,
        on_delete=models.PROTECT,
        related_name='products',
        verbose_name='סדרה'
    )

    parent_model = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='derived_models',
        verbose_name='תת-דגם אב'
    )
    required_customizers = models.ManyToManyField(
        'Customizer',
        blank=True,
        related_name='required_for_products',
        verbose_name='קסטומייזרים חובה'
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
        help_text="קוד ייחודי לחיפוש מהיר על ידי מנהל (למשל cmz1)",
    )
    name = models.CharField(max_length=255, verbose_name="שם")
    description = models.TextField(
        blank=True, null=True, verbose_name="תיאור"
    )
    active = models.BooleanField(
        default=True, verbose_name="פעיל", db_index=True
    )

    hidden_in_sales = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name="מוסתר במכירות (טכני)",
        help_text="אם מסומן, הקסטומייזר לא יופיע בחיפוש בהזמנה (משמש כתחליף טכני לפתיחה החוצה)",
    )
    outward_replacement = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inward_originals",
        verbose_name="תחליף לפתיחה החוצה (OUT)",
        help_text="קסטומייזר שיחליף את הנוכחי אוטומטית עבור דלתות הנפתחות החוצה",
    )

    # --- Catalog hierarchy link (Optional / Nullable) ---
    product_types = models.ManyToManyField(
        "ProductType",
        blank=True,
        related_name="customizers",
        verbose_name="משפחות מוצרים",
    )
    product_families = models.ManyToManyField(
        "ProductFamily",
        blank=True,
        related_name="customizers",
        verbose_name="דגמים",
    )
    product_models = models.ManyToManyField(
        "ProductModel",
        blank=True,
        related_name="customizers",
        verbose_name="תתי-דגמים",
    )

    hardware = models.ForeignKey(
        Hardware,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="customizers",
        verbose_name="פרזול",
        help_text="קישור ישיר לפריט במחסן להזמנה אוטומטית",
    )

    # --- Engine/Pipeline settings (Strategy & Chain of Responsibility) ---
    tag = models.CharField(
        max_length=100,
        db_index=True,
        verbose_name="תג / אלגוריתם",
        help_text="תגיות מופרדות בפסיקים לקביעת דוחות, מדבקות ותנאי החלפה (למשל: ON_LABEL, DOORS_REPORT, FRAMES_REPORT, DOOR_CLOSER).",
    )
    plugin_code = models.CharField(
        max_length=64,
        blank=True,
        default='',
        db_index=True,
        verbose_name="פלאגין עיבוד (Plugin)",
        help_text="לוגיקה מיוחדת לקסטומייזר (השאירו ריק עבור התנהגות רגילה של המערכת).",
    )

    bom_overrides = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="דריסות BOM",
        help_text='JSON בפורמט: {"materials": {"filling": "SKU", "covering": ""}, "pictograms": {"filling_preset": "שם פריסט"}}. מחרוזת ריקה "" מסירה את החומר.',
    )

    # --- Parameters 1..5 (Labels, Required Flags, Default Values, Hints) ---
    par1_label = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="פרמטר 1: תווית",
    )
    par1_required = models.BooleanField(
        default=False,
        verbose_name="פרמטר 1: שדה חובה",
    )
    par1_value = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="פרמטר 1: ערך ברירת מחדל",
    )
    par1_hint = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="פרמטר 1: רמז",
    )

    par2_label = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="פרמטר 2: תווית",
    )
    par2_required = models.BooleanField(
        default=False,
        verbose_name="פרמטר 2: שדה חובה",
    )
    par2_value = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="פרמטר 2: ערך ברירת מחדל",
    )
    par2_hint = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="פרמטר 2: רמז",
    )

    par3_label = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="פרמטר 3: תווית",
    )
    par3_required = models.BooleanField(
        default=False,
        verbose_name="פרמטר 3: שדה חובה",
    )
    par3_value = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="פרמטר 3: ערך ברירת מחדל",
    )
    par3_hint = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="פרמטר 3: רמז",
    )

    par4_label = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="פרמטר 4: תווית",
    )
    par4_required = models.BooleanField(
        default=False,
        verbose_name="פרמטר 4: שדה חובה",
    )
    par4_value = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="פרמטר 4: ערך ברירת מחדל",
    )
    par4_hint = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="פרמטר 4: רמז",
    )

    par5_label = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="פרמטר 5: תווית",
    )
    par5_required = models.BooleanField(
        default=False,
        verbose_name="פרמטר 5: שדה חובה",
    )
    par5_value = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="פרמטר 5: ערך ברירת מחדל",
    )
    par5_hint = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="פרמטר 5: רמז",
    )

    par1_options = models.TextField(
        blank=True,
        null=True,
        verbose_name="פרמטר 1: אפשרויות",
        help_text="אפשרויות מופרדות בפסיקים. לפריטי מלאי השתמשו ב-SKU=קידומת:תווית (למשל SKU=hrdw121-12:צילינדר), ולערכים כלליים ב-KEY:תווית (למשל NONE:ללא, WC:תפוס/פנוי).",
    )
    par2_options = models.TextField(
        blank=True,
        null=True,
        verbose_name="פרמטר 2: אפשרויות",
        help_text="אפשרויות מופרדות בפסיקים. לפריטי מלאי השתמשו ב-SKU=קידומת:תווית (למשל SKU=hrdw121-12:צילינדר), ולערכים כלליים ב-KEY:תווית (למשל NONE:ללא, WC:תפוס/פנוי).",
    )
    par3_options = models.TextField(
        blank=True,
        null=True,
        verbose_name="פרמטר 3: אפשרויות",
        help_text="אפשרויות מופרדות בפסיקים. לפריטי מלאי השתמשו ב-SKU=קידומת:תווית (למשל SKU=hrdw121-12:צילינדר), ולערכים כלליים ב-KEY:תווית (למשל NONE:ללא, WC:תפוס/פנוי).",
    )
    par4_options = models.TextField(
        blank=True,
        null=True,
        verbose_name="פרמטר 4: אפשרויות",
        help_text="אפשרויות מופרדות בפסיקים. לפריטי מלאי השתמשו ב-SKU=קידומת:תווית (למשל SKU=hrdw121-12:צילינדר), ולערכים כלליים ב-KEY:תווית (למשל NONE:ללא, WC:תפוס/פנוי).",
    )
    par5_options = models.TextField(
        blank=True,
        null=True,
        verbose_name="פרמטר 5: אפשרויות",
        help_text="אפשרויות מופרדות בפסיקים. לפריטי מלאי השתמשו ב-SKU=קידומת:תווית (למשל SKU=hrdw121-12:צילינדר), ולערכים כלליים ב-KEY:תווית (למשל NONE:ללא, WC:תפוס/פנוי).",
    )

    class Meta:
        db_table = "customizers"
        verbose_name = "קסטומייזר / אפשרות"
        verbose_name_plural = "קסטומייזרים / אפשרויות"
        ordering = ["tag", "code"]

    def __str__(self):
        return f"[{self.code}] {self.name}"

    def get_parameter_options(self, par_number):
        """
        Parses the raw comma-separated option string into a structured list of key-value tuples.
        """
        field_name = f"par{par_number}_options"
        options_str = getattr(self, field_name, "") or ""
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
            errors['outward_replacement'] = "קסטומייזר לא יכול להפנות לעצמו כתחליף."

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

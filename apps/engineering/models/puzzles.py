import re

from django.db import models


class PuzzleBlockPrototype(models.Model):
    class FillType(models.TextChoices):
        SOLID = 'SOLID', 'צבע אחיד'
        PATTERN = 'PATTERN', 'תבנית SVG'

    code = models.CharField(
        max_length=50,
        unique=True,
        verbose_name="קוד אב טיפוס",
        help_text="לדוגמה: pine_timber, green_hdf, tubular_core",
    )
    name = models.CharField(max_length=100, verbose_name="שם")
    fill_type = models.CharField(
        max_length=10,
        choices=FillType.choices,
        default=FillType.SOLID,
        verbose_name="סוג מילוי",
    )
    fill_color = models.CharField(max_length=30, default="#fab005", verbose_name="צבע מילוי (HEX)")
    pattern_svg = models.TextField(
        blank=True,
        default="",
        verbose_name="קוד SVG של תבנית",
        help_text="תגית <pattern ...>...</pattern> או רק התוכן הפנימי (circle, path, line)",
    )
    border_color = models.CharField(max_length=30, default="#000000", verbose_name="צבע גבול")
    border_width = models.FloatField(default=1.0, verbose_name="עובי גבול")
    border_dasharray = models.CharField(max_length=30, blank=True, default="", verbose_name="קו מקווקו")
    opacity = models.FloatField(default=1.0, verbose_name="אטימות (0.0 - 1.0)")
    default_text_color = models.CharField(max_length=30, default="#000000", verbose_name="צבע טקסט")
    default_font_size = models.PositiveSmallIntegerField(default=11, verbose_name="גודל גופן")

    class Meta:
        db_table = 'production_puzzleblockprototype'
        verbose_name = "אב טיפוס של בלוק פאזל"
        verbose_name_plural = "אבות טיפוס של בלוקי פאזל"
        ordering = ['name']

    @property
    def pattern_id(self) -> str:
        return f"pat_{self.code}"

    @property
    def svg_content(self) -> str:
        raw = (self.pattern_svg or "").strip()
        if not raw:
            return ""
        if raw.lstrip().startswith("<pattern"):
            if re.search(r'\bid\s*=\s*["\'][^"\']*["\']', raw):
                return re.sub(r'\bid\s*=\s*["\'][^"\']*["\']', f'id="{self.pattern_id}"', raw, count=1)
            return raw.replace("<pattern", f'<pattern id="{self.pattern_id}"', 1)
        return (
            f'<pattern id="{self.pattern_id}" width="20" height="20" '
            f'patternUnits="userSpaceOnUse">{raw}</pattern>'
        )

    def __str__(self):
        return f"{self.name} [{self.code}]"


class PuzzlePreset(models.Model):
    name = models.CharField(max_length=100, unique=True, verbose_name="שם פריסט")
    description = models.TextField(blank=True, verbose_name="תיאור")
    blocks_config = models.JSONField(
        default=list,
        blank=True,
        verbose_name="הגדרת בלוקים",
        help_text="מומלץ לערוך דרך סטודיו הפאזל הוויזואלי (קישור 'פתח בעורך' בטבלת הפריסטים).",
    )
    
    class Meta:
        db_table = 'production_puzzlepreset'
        verbose_name = "פריסט צומת (פיקטוגרמה)"
        verbose_name_plural = "פריסטים של צמתים (פיקטוגרמות)"
        ordering = ['name']

    def __str__(self):
        return self.name


class CustomizerPuzzleMapping(models.Model):
    customizer = models.OneToOneField(
        'catalog.Customizer',
        on_delete=models.CASCADE,
        related_name='puzzle_mapping',
        verbose_name="התאמה אישית",
    )
    preset = models.ForeignKey(
        PuzzlePreset,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='customizer_mappings',
        verbose_name="פיקטוגרמה",
    )

    class Meta:
        db_table = 'production_customizerpuzzlemapping'
        verbose_name = "מיפוי פיקטוגרמה להתאמה אישית"
        verbose_name_plural = "מיפויי פיקטוגרמות להתאמות אישיות"

    def __str__(self):
        return f"{self.customizer.name} -> {self.preset.name if self.preset else 'ללא פיקטוגרמה'}"

from django.db import models


class MachineParamsMixin(models.Model):
    """Общий миксин машинозависимых параметров для всех таблиц макросов ЧПУ."""

    params = models.JSONField(
        default=dict,
        blank=True,
        verbose_name='פרמטרים למכונות (JSON)',
        help_text='לדוגמה: {"z": 2.0, "ESSEPIGI": {"name": "F1", "slot": 10}, "ACCORD_STD": {"name": 15}}',
    )

    class Meta:
        abstract = True

    def get_param(self, machine: str, key: str, family_code: str = '', default=None):
        """
        Ищет параметр в params по приоритету:
          1. params[MACHINE]["by_family"][family_code][key]
          2. params[MACHINE][key]
          3. params["by_family"][family_code][key]  (общее переопределение по семейству)
          4. params[key]                            (общий параметр в корне JSON)
          5. default
        """
        data = self.params if isinstance(self.params, dict) else {}
        machine_key = (machine or '').strip().upper()
        fam_key = (family_code or '').strip()

        machine_cfg = None
        if machine_key:
            raw_cfg = data.get(machine_key)
            if isinstance(raw_cfg, dict):
                machine_cfg = raw_cfg
            else:
                for k, v in data.items():
                    if isinstance(k, str) and k.strip().upper() == machine_key and isinstance(v, dict):
                        machine_cfg = v
                        break

        if isinstance(machine_cfg, dict):
            if fam_key:
                by_family = machine_cfg.get('by_family')
                if isinstance(by_family, dict):
                    fam_cfg = by_family.get(fam_key)
                    if isinstance(fam_cfg, dict) and key in fam_cfg and fam_cfg[key] is not None:
                        return fam_cfg[key]
            if key in machine_cfg and machine_cfg[key] is not None:
                return machine_cfg[key]

        if fam_key:
            root_by_family = data.get('by_family')
            if isinstance(root_by_family, dict):
                fam_cfg = root_by_family.get(fam_key)
                if isinstance(fam_cfg, dict) and key in fam_cfg and fam_cfg[key] is not None:
                    return fam_cfg[key]

        if key in data and data[key] is not None:
            return data[key]

        return default

    def get_macro_name(self, machine: str, family_code: str = '') -> str:
        """
        Возвращает имя/код макроса для станка:
        ищет ключ 'name' (станок+семейство -> станок -> корень JSON),
        иначе откатывается на поле модели file_name.
        """
        val = self.get_param(machine, 'name', family_code=family_code)
        if val is None or val == '':
            val = getattr(self, 'file_name', '') or ''
        return str(val).strip()


class CustomizerMacroFile(MachineParamsMixin):
    customizer = models.OneToOneField(
        'catalog.Customizer',
        on_delete=models.CASCADE,
        related_name='macro_file',
        verbose_name='התאמה אישית',
    )
    file_name = models.CharField(
        max_length=100,
        blank=True,
        default='',
        verbose_name="שם קובץ / מאקרו",
        help_text="השאר ריק אם ההתאמה רק משנה פרמטר של מנעול/ציר דרך params.",
    )
    description = models.CharField(max_length=255, blank=True, verbose_name="תיאור")

    class Meta:
        db_table = 'production_customizermacrofile'
        ordering = ['file_name']
        verbose_name = 'קובץ התאמה אישית'
        verbose_name_plural = 'קבצי התאמות אישיות'

    def __str__(self):
        label = self.file_name or self.customizer.name
        return f"{label} ({self.description})" if self.description else label


class PerimeterRoutingFile(MachineParamsMixin):
    file_name = models.CharField(max_length=100, unique=True, verbose_name="שם קובץ")
    description = models.CharField(max_length=255, blank=True, verbose_name="תיאור")
    rebate = models.BooleanField(default=False, verbose_name="פלץ")
    doors = models.ManyToManyField(
        'catalog.ProductFamily',
        blank=True,
        related_name='perimeter_routings',
        verbose_name='משפחת מוצרים',
    )

    class Meta:
        db_table = 'production_perimeterroutingfile'
        ordering = ['id']
        verbose_name = 'קובץ ניקוי היקפי'
        verbose_name_plural = 'קבצי ניקוי היקפי'

    def __str__(self):
        return f"{self.file_name} ({self.description})" if self.description else self.file_name


class HardwareMacroFile(MachineParamsMixin):
    file_name = models.CharField(max_length=100, unique=True, verbose_name="שם קובץ / מאקרו")
    description = models.CharField(max_length=255, blank=True, verbose_name="תיאור")
    hardware = models.ManyToManyField(
        'catalog.Hardware',
        blank=True,
        related_name='macro_files',
        verbose_name='פרזול',
    )
    machining_feature = models.ForeignKey(
        'catalog.MachiningFeature',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name='מאפיין עיבוד מיוחד',
    )
    label_name = models.CharField(
        max_length=128,
        blank=True,
        default="",
        verbose_name="שם להדפסה על מדבקה",
        help_text="טקסט קצר למפעיל (למשל: מנעול מגנט חורים קטנים). אם ריק — יוצג שם הפרזול + מאפיין העיבוד.",
    )
    door_families = models.ManyToManyField(
        'catalog.ProductFamily',
        blank=True,
        related_name='hardware_macro_files',
        verbose_name='משפחות דלתות',
    )

    class Meta:
        db_table = 'production_hardwaremacrofile'
        ordering = ['file_name']
        verbose_name = 'קובץ מאקרו פרזול'
        verbose_name_plural = 'קבצי מאקרו פרזול'

    def __str__(self):
        return f"{self.file_name} ({self.description})" if self.description else self.file_name


class FrontEngravingFile(MachineParamsMixin):
    front = models.OneToOneField(
        'catalog.Front',
        on_delete=models.CASCADE,
        related_name='engraving_file',
        verbose_name='חזית / דוגמה',
    )
    file_name = models.CharField(max_length=100, unique=True, verbose_name="שם קובץ / מאקרו")
    description = models.CharField(max_length=255, blank=True, verbose_name="תיאור")

    class Meta:
        db_table = 'production_frontengravingfile'
        ordering = ['file_name']
        verbose_name = 'קובץ חריטה לחזית'
        verbose_name_plural = 'קבצי חריטה לחזיתות'

    def __str__(self):
        return f"{self.file_name} ({self.description})" if self.description else self.file_name

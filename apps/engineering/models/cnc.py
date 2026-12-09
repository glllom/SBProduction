import re

from django.core.exceptions import ValidationError
from django.db import models

_PLACEHOLDER_RE = re.compile(r'\{(par[1-5]|value)\}')
_PAR_NAME_RE = re.compile(r'^par([1-5])$')


class MachineParamsMixin(models.Model):
    """Shared machine-dependent JSON parameters mixin for all CNC macro tables."""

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
        Resolves a parameter from params by priority:
          1. params[MACHINE]["by_family"][family_code][key]
          2. params[MACHINE][key]
          3. params["by_family"][family_code][key]
          4. params[key]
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
        Returns the macro name/code for the target machine:
        checks 'name' (machine+family -> machine -> family -> root JSON),
        falling back to model field file_name.
        """
        val = self.get_param(machine, 'name', family_code=family_code)
        if val is None or val == '':
            val = getattr(self, 'file_name', '') or ''
        return str(val).strip()


class HardwareCustomizerMacro(MachineParamsMixin):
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
        verbose_name='שם קובץ / מאקרו',
        help_text='השאר ריק אם ההתאמה רק מוסיפה סיומת למנעול/ציר דרך params.',
    )
    label_name = models.CharField(
        max_length=128,
        blank=True,
        default='',
        verbose_name='שם להדפסה על מדבקה',
        help_text='טקסט קצר למפעיל (אופציונלי). אם ריק — יוצג שם הפרזול.',
    )
    description = models.CharField(max_length=255, blank=True, verbose_name='תיאור')

    class Meta:
        ordering = ['file_name', 'id']
        verbose_name = 'מאקרו פרזול / קסטומייזר'
        verbose_name_plural = 'מאקרו פרזול וקסטומייזרים'

    def __str__(self):
        label = self.file_name or self.customizer.name
        return f"{label} ({self.description})" if self.description else label

    def clean(self):
        super().clean()
        if self.params in (None, ''):
            self.params = {}
        if not isinstance(self.params, dict):
            raise ValidationError({'params': 'שדה הפרמטרים חייב להיות אובייקט JSON.'})

        if not self.customizer_id:
            return

        errors: list[str] = []
        cust = self.customizer

        def _get_allowed_keys(par_name: str) -> set[str] | None:
            m = _PAR_NAME_RE.match(str(par_name or '').strip())
            if not m:
                errors.append(f'שם פרמטר לא חוקי "{par_name}" (מותר par1..par5).')
                return None
            par_num = int(m.group(1))
            options = cust.get_parameter_options(par_num)
            if not options:
                errors.append(
                    f'לא ניתן להשתמש ב-{par_name} לבניית שם מאקרו/סיומת — '
                    f'לפרמטר חייבת להיות רשימת אפשרויות סגורה (לא טקסט חופשי).'
                )
                return None
            return {k.strip().upper() for k, _ in options}

        def _check_name_placeholders(raw_name) -> None:
            if not isinstance(raw_name, str):
                return
            for token in _PLACEHOLDER_RE.findall(raw_name):
                if token.startswith('par'):
                    _get_allowed_keys(token)

        def _walk_config(cfg: dict, path: str = '') -> None:
            _check_name_placeholders(cfg.get('name'))

            # Validate value_params: "par1" or ["par1", "par2"]
            v_params = cfg.get('value_params')
            if v_params is not None:
                if isinstance(v_params, str):
                    v_params = [v_params]
                if not isinstance(v_params, list):
                    errors.append(f'{path}value_params חייב להיות מחרוזת או רשימה.')
                else:
                    for p in v_params:
                        _get_allowed_keys(p)

            # Validate param_map: {"par1": {"200": "1", ...}}
            p_map = cfg.get('param_map')
            if p_map is not None:
                if not isinstance(p_map, dict):
                    errors.append(f'{path}param_map חייב להיות אובייקט JSON.')
                else:
                    for par_name, mapping in p_map.items():
                        allowed = _get_allowed_keys(par_name)
                        if mapping in ('raw', True) or (isinstance(mapping, dict) and not mapping):
                            continue
                        if not isinstance(mapping, dict):
                            errors.append(f'{path}param_map.{par_name} חייב להיות מילון או "raw".')
                            continue
                        for opt_key, out_val in mapping.items():
                            if allowed is not None and str(opt_key).strip().upper() not in allowed:
                                errors.append(
                                    f'{path}param_map.{par_name}: האפשרות "{opt_key}" '
                                    f'לא קיימת ברשימת האפשרויות של הקסטומייזר.'
                                )
                            if out_val in (None, '') or any(ch.isspace() for ch in str(out_val)):
                                errors.append(
                                    f'{path}param_map.{par_name}["{opt_key}"]: '
                                    f'ערך היעד לא יכול להיות ריק או להכיל רווחים.'
                                )

            # Validate lock_suffix_by_param: {"par1": {"none": {"suffix": "_xx", "label": "..."}}}
            s_map = cfg.get('lock_suffix_by_param')
            if s_map is not None:
                if not isinstance(s_map, dict):
                    errors.append(f'{path}lock_suffix_by_param חייב להיות אובייקט JSON.')
                else:
                    for par_name, mapping in s_map.items():
                        allowed = _get_allowed_keys(par_name)
                        if not isinstance(mapping, dict):
                            errors.append(f'{path}lock_suffix_by_param.{par_name} חייב להיות מילון.')
                            continue
                        for opt_key in mapping.keys():
                            if allowed is not None and str(opt_key).strip().upper() not in allowed:
                                errors.append(
                                    f'{path}lock_suffix_by_param.{par_name}: האפשרות "{opt_key}" '
                                    f'לא קיימת ברשימת האפשרויות של הקסטומייזר.'
                                )

            # Validate lock_suffix_by_handle: {"no_rosette": {"suffix": "_h", "order": 5, "label": "..."}}
            h_map = cfg.get('lock_suffix_by_handle')
            if h_map is not None:
                if not isinstance(h_map, dict):
                    errors.append(f'{path}lock_suffix_by_handle חייב להיות אובייקט JSON.')
                else:
                    for trait_key in h_map.keys():
                        if not str(trait_key or '').strip():
                            errors.append(f'{path}lock_suffix_by_handle: מפתח מאפיין ידית לא יכול להיות ריק.')

            # Recurse into machine sections and by_family overrides
            reserved = {
                'value_params',
                'param_map',
                'lock_suffix_by_param',
                'lock_suffix_by_handle',
                'lock_suffix',
            }
            for k, v in cfg.items():
                if k not in reserved and isinstance(v, dict):
                    _walk_config(v, f'{path}{k}.')

        _check_name_placeholders(self.file_name)
        _walk_config(self.params)

        if errors:
            raise ValidationError({'params': errors})


class PerimeterRoutingFile(MachineParamsMixin):
    file_name = models.CharField(max_length=100, unique=True, verbose_name='שם קובץ')
    description = models.CharField(max_length=255, blank=True, verbose_name='תיאור')
    rebate = models.BooleanField(default=False, verbose_name='פלץ')
    doors = models.ManyToManyField(
        'catalog.ProductFamily',
        blank=True,
        related_name='perimeter_routings',
        verbose_name='דגמי דלתות',
    )

    class Meta:
        db_table = 'production_perimeterroutingfile'
        ordering = ['id']
        verbose_name = 'קובץ ניקוי היקפי'
        verbose_name_plural = 'קבצי ניקוי היקפי'

    def __str__(self):
        return f"{self.file_name} ({self.description})" if self.description else self.file_name


class FrontEngravingFile(MachineParamsMixin):
    front = models.OneToOneField(
        'catalog.Front',
        on_delete=models.CASCADE,
        related_name='engraving_file',
        verbose_name='חזית / דוגמה',
    )
    file_name = models.CharField(max_length=100, unique=True, verbose_name='שם קובץ / מאקרו')
    description = models.CharField(max_length=255, blank=True, verbose_name='תיאור')

    class Meta:
        db_table = 'production_frontengravingfile'
        ordering = ['file_name']
        verbose_name = 'קובץ חריטה לחזית'
        verbose_name_plural = 'קבצי חריטה לחזיתות'

    def __str__(self):
        return f"{self.file_name} ({self.description})" if self.description else self.file_name

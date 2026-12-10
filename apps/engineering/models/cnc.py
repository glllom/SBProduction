from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from django.core.exceptions import ValidationError
from django.db import models

_PLACEHOLDER_RE = re.compile(r'\{(par[1-5]|value)\}')
_PAR_NAME_RE = re.compile(r'^par([1-5])$')


class MachineParamsMixin(models.Model):
    """Shared machine-dependent JSON parameters mixin for all production data tables."""

    params = models.JSONField(
        default=dict,
        blank=True,
        verbose_name='פרמטרים למכונות (JSON)',
        help_text='לדוגמה: {"modifiers": {"outward": {"label": "פתיחה החוצה", "suffix": "_out"}}, "machine_parameters": {"ESSEPIGI": {"z": {"0.4": ["f04"]}}}}',
    )

    class Meta:
        abstract = True

    @staticmethod
    def _find_section(mapping: dict[str, Any], target: str) -> dict[str, Any] | None:
        if target in mapping and isinstance(mapping[target], dict):
            return mapping[target]
        target_up = target.upper()
        for k, v in mapping.items():
            if isinstance(k, str) and k.strip().upper() == target_up and isinstance(v, dict):
                return v
        return None

    def get_param(
            self,
            machine: str,
            key: str,
            family_code: str = '',
            default: Any = None,
    ) -> Any:
        """
        Resolves a parameter from params by priority:
          1. params["machine_parameters"][MACHINE]["by_family"][family_code][key]
          2. params["machine_parameters"][MACHINE][key]
          3. params[MACHINE]["by_family"][family_code][key]
          4. params[MACHINE][key]
          5. params["by_family"][family_code][key]
          6. params[key]
          7. default
        """
        data = self.params if isinstance(self.params, dict) else {}
        machine_key = (machine or '').strip().upper()
        fam_key = (family_code or '').strip()

        def _extract_from_cfg(cfg: dict[str, Any]) -> Any:
            if fam_key:
                by_family = cfg.get('by_family')
                if isinstance(by_family, dict):
                    fam_cfg = self._find_section(by_family, fam_key)
                    if isinstance(fam_cfg, dict) and key in fam_cfg and fam_cfg[key] is not None:
                        return fam_cfg[key]
            if key in cfg and cfg[key] is not None:
                return cfg[key]
            return None

        if machine_key:
            mp = data.get('machine_parameters')
            if isinstance(mp, dict):
                mp_cfg = self._find_section(mp, machine_key)
                if mp_cfg is not None:
                    val = _extract_from_cfg(mp_cfg)
                    if val is not None:
                        return val

            direct_cfg = self._find_section(data, machine_key)
            if direct_cfg is not None:
                val = _extract_from_cfg(direct_cfg)
                if val is not None:
                    return val

        if fam_key:
            root_by_family = data.get('by_family')
            if isinstance(root_by_family, dict):
                fam_cfg = self._find_section(root_by_family, fam_key)
                if isinstance(fam_cfg, dict) and key in fam_cfg and fam_cfg[key] is not None:
                    return fam_cfg[key]

        if key in data and data[key] is not None:
            return data[key]

        return default

    def get_macro_name(self, machine: str, family_code: str = '') -> str:
        """Returns the macro name/code from JSON key 'name', falling back to file_name."""
        val = self.get_param(machine, 'name', family_code=family_code)
        if val is None or val == '':
            val = getattr(self, 'file_name', '') or ''
        return str(val).strip()

    def resolve_modifiers(
            self,
            conditions: Iterable[str],
            machine: str = '',
            family_code: str = '',
    ) -> tuple[list[str], list[str]]:
        """
        Resolves ordered (macro_suffixes, label_suffixes) from params['modifiers']
        for the given active conditions (e.g. ['outward', 'double_door']).
        """
        mods = self.get_param(machine, 'modifiers', family_code=family_code)
        if not isinstance(mods, dict) or not mods:
            return [], []

        mods_by_upper = {
            str(k).strip().upper(): v
            for k, v in mods.items()
            if str(k or '').strip()
        }

        collected: list[tuple[int, int, str, str]] = []
        seq = 0
        for raw_cond in conditions:
            cond_key = str(raw_cond or '').strip().upper()
            if not cond_key or cond_key not in mods_by_upper:
                continue

            cfg = mods_by_upper[cond_key]
            if isinstance(cfg, dict):
                sfx = str(cfg.get('suffix') or '').strip()
                lbl = str(cfg.get('label') or cfg.get('label_suffix') or '').strip()
                raw_order = cfg.get('order')
                order = int(raw_order) if raw_order is not None else 50
            elif isinstance(cfg, str) and cfg.strip():
                sfx = ''
                lbl = cfg.strip()
                order = 50
            else:
                continue

            if sfx or lbl:
                collected.append((order, seq, sfx, lbl))
                seq += 1

        collected.sort(key=lambda item: (item[0], item[1]))

        macro_suffixes: list[str] = []
        label_suffixes: list[str] = []
        seen_macro: set[str] = set()
        seen_label: set[str] = set()

        for _, _, sfx, lbl in collected:
            if sfx and sfx not in seen_macro:
                macro_suffixes.append(sfx)
                seen_macro.add(sfx)
            if lbl and lbl not in seen_label:
                label_suffixes.append(lbl)
                seen_label.add(lbl)

        return macro_suffixes, label_suffixes


class CustomizerProductionData(MachineParamsMixin):
    customizer = models.OneToOneField(
        'catalog.Customizer',
        on_delete=models.CASCADE,
        related_name='production_data',
        verbose_name='התאמה אישית',
    )
    file_name = models.CharField(
        max_length=100,
        blank=True,
        default='',
        verbose_name='שם קובץ / מאקרו',
        help_text='השאר ריק אם ההתאמה משפיעה רק על דוחות/מדבקות או מוסיפה סיומת דרך params.',
    )
    label_name = models.CharField(
        max_length=128,
        blank=True,
        default='',
        verbose_name='שם להדפסה על מדבקה',
        help_text='טקסט קצר למפעיל (אופציונלי). אם ריק — יוצג שם הפרזול/הקסטומייזר.',
    )
    description = models.CharField(max_length=255, blank=True, verbose_name='תיאור')

    class Meta:
        ordering = ['file_name', 'id']
        verbose_name = 'נתוני ייצור לקסטומייזר'
        verbose_name_plural = 'נתוני ייצור לקסטומייזרים'

    def __str__(self) -> str:
        label = self.file_name or (self.customizer.name if self.customizer_id else f'#{self.pk}')
        return f"{label} ({self.description})" if self.description else label

    def clean(self) -> None:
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

        def _check_name_placeholders(raw_name: Any) -> None:
            if not isinstance(raw_name, str):
                return
            for token in _PLACEHOLDER_RE.findall(raw_name):
                if token.startswith('par'):
                    _get_allowed_keys(token)

        def _walk_config(cfg: dict[str, Any], path: str = '') -> None:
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

            # Validate lock_suffix_by_handle: {"small_rosette": {"suffix": "_19", "order": 5, "label": "..."}}
            h_map = cfg.get('lock_suffix_by_handle')
            if h_map is not None:
                if not isinstance(h_map, dict):
                    errors.append(f'{path}lock_suffix_by_handle חייב להיות אובייקט JSON.')
                else:
                    for trait_key in h_map.keys():
                        if not str(trait_key or '').strip():
                            errors.append(f'{path}lock_suffix_by_handle: מפתח מאפיין ידית לא יכול להיות ריק.')

            # Validate modifiers: {"outward": {"label": "פתיחה החוצה", "suffix": "_out", "order": 10}}
            mods = cfg.get('modifiers')
            if mods is not None:
                if not isinstance(mods, dict):
                    errors.append(f'{path}modifiers חייב להיות אובייקט JSON.')
                else:
                    for cond_key, mod_cfg in mods.items():
                        if not str(cond_key or '').strip():
                            errors.append(f'{path}modifiers: מפתח תנאי לא יכול להיות ריק.')
                        elif not isinstance(mod_cfg, (dict, str)):
                            errors.append(f'{path}modifiers.{cond_key} חייב להיות אובייקט JSON או מחרוזת.')

            reserved = {
                'value_params',
                'param_map',
                'lock_suffix_by_param',
                'lock_suffix_by_handle',
                'lock_suffix',
                'modifiers',
            }
            for k, v in cfg.items():
                if k not in reserved and isinstance(v, dict):
                    _walk_config(v, f'{path}{k}.')

        _check_name_placeholders(self.file_name)
        _walk_config(self.params)

        if errors:
            raise ValidationError({'params': errors})


class PerimeterProductionData(MachineParamsMixin):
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
        verbose_name = 'נתוני ייצור לניקוי היקפי'
        verbose_name_plural = 'נתוני ייצור לניקוי היקפי'

    def __str__(self) -> str:
        return f"{self.file_name} ({self.description})" if self.description else self.file_name


class FrontProductionData(MachineParamsMixin):
    front = models.OneToOneField(
        'catalog.Front',
        on_delete=models.CASCADE,
        related_name='production_data',
        verbose_name='חזית / דוגמה',
    )
    file_name = models.CharField(max_length=100, unique=True, verbose_name='שם קובץ / מאקרו')
    description = models.CharField(max_length=255, blank=True, verbose_name='תיאור')

    class Meta:
        db_table = 'production_frontengravingfile'
        ordering = ['file_name']
        verbose_name = 'נתוני ייצור לחזית'
        verbose_name_plural = 'נתוני ייצור לחזיתות'

    def __str__(self) -> str:
        return f"{self.file_name} ({self.description})" if self.description else self.file_name

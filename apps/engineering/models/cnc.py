from __future__ import annotations

import copy
import re
from collections.abc import Iterable
from typing import Any

from django.core.exceptions import ValidationError
from django.db import models

_PLACEHOLDER_RE = re.compile(r'\{(par[1-5]|value)\}')
_PAR_NAME_RE = re.compile(r'^par([1-5])$')

_VALID_TARGETS = frozenset(('self', 'lock', 'hinge'))
_EFFECT_KEYS = frozenset(('name', 'value', 'suffix', 'label', 'label_override', 'order'))
_MERGE_DICT_KEYS = frozenset(('by_param', 'modifiers', 'flags'))


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merges two config dicts; nested dicts are merged recursively, scalars are replaced."""
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def _strip_structural_keys(cfg: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in cfg.items() if k not in ('machines', 'by_family')}


def _find_section(mapping: dict[str, Any], target: str) -> dict[str, Any] | None:
    """Case-insensitive dict lookup; supports comma-separated keys (e.g. 'f03,f07')."""
    if not isinstance(mapping, dict) or not target:
        return None
    if target in mapping and isinstance(mapping[target], dict):
        return mapping[target]
    target_up = target.strip().upper()
    for k, v in mapping.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        tokens = [t.strip().upper() for t in k.split(',') if t.strip()]
        if target_up in tokens:
            return v
    return None


class MachineParamsMixin(models.Model):
    """Shared machine-dependent JSON parameters mixin for all production data tables."""

    params = models.JSONField(
        default=dict,
        blank=True,
        verbose_name='פרמטרים למכונות (JSON)',
        help_text=(
            'מבנה אחיד: {"label": "...", "by_param": {"par1": {...}}, '
            '"modifiers": {"outward": {"suffix": "_out", "label": "החוצה"}}, '
            '"machines": {"ESSEPIGI": {"slot": 2, "z": 0.4}, "ACCORD_STD": {"name": "..."}}}'
        ),
    )

    class Meta:
        abstract = True

    def get_effective_config(
            self,
            machine: str = '',
            family_code: str = '',
            fallback_machine: str = '',
    ) -> dict[str, Any]:
        """
        Resolves and merges config layers from general to specific:
          1. root params
          2. root.by_family[family_code]
          3. machines[fallback_machine] (+ its by_family[family_code])
          4. machines[machine] (+ its by_family[family_code])
        """
        data = self.params if isinstance(self.params, dict) else {}
        fam_key = (family_code or '').strip()

        merged = _strip_structural_keys(data)
        if fam_key:
            fam_cfg = _find_section(data.get('by_family'), fam_key)
            if fam_cfg:
                merged = _deep_merge(merged, _strip_structural_keys(fam_cfg))

        machines_map = data.get('machines')
        if isinstance(machines_map, dict):
            machine_chain: list[str] = []
            fb = (fallback_machine or '').strip().upper()
            mc = (machine or '').strip().upper()
            if fb and fb != mc:
                machine_chain.append(fb)
            if mc:
                machine_chain.append(mc)

            for m_key in machine_chain:
                m_cfg = _find_section(machines_map, m_key)
                if not m_cfg:
                    continue
                merged = _deep_merge(merged, _strip_structural_keys(m_cfg))
                if fam_key:
                    m_fam_cfg = _find_section(m_cfg.get('by_family'), fam_key)
                    if m_fam_cfg:
                        merged = _deep_merge(merged, _strip_structural_keys(m_fam_cfg))

        return merged

    def get_param(
            self,
            machine: str,
            key: str,
            family_code: str = '',
            default: Any = None,
            fallback_machine: str = '',
    ) -> Any:
        """Reads a single key from the merged effective config."""
        cfg = self.get_effective_config(
            machine=machine,
            family_code=family_code,
            fallback_machine=fallback_machine,
        )
        val = cfg.get(key)
        return default if val is None else val

    def get_flag(
            self,
            key: str,
            machine: str = '',
            family_code: str = '',
            default: bool = False,
    ) -> bool:
        """Reads a boolean engine flag from params['flags']."""
        flags = self.get_param(machine, 'flags', family_code=family_code, default={})
        if isinstance(flags, dict) and key in flags:
            return bool(flags[key])
        return default

    def get_macro_name(
            self,
            machine: str,
            family_code: str = '',
            fallback_machine: str = '',
    ) -> str:
        """Returns the macro name/code from JSON key 'name', falling back to file_name."""
        val = self.get_param(
            machine,
            'name',
            family_code=family_code,
            fallback_machine=fallback_machine,
        )
        if val is None or val == '':
            val = getattr(self, 'file_name', '') or ''
        return str(val).strip()

    def resolve_modifiers(
            self,
            conditions: Iterable[str],
            machine: str = '',
            family_code: str = '',
            fallback_machine: str = '',
    ) -> tuple[list[str], list[str]]:
        """
        Resolves ordered (macro_suffixes, label_suffixes) from merged params['modifiers']
        for the given active conditions (e.g. ['outward', 'double_door', 'paint']).
        """
        mods = self.get_param(
            machine,
            'modifiers',
            family_code=family_code,
            fallback_machine=fallback_machine,
        )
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
                lbl = str(cfg.get('label') or '').strip()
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
                    f'לא ניתן להשתמש ב-{par_name} ב-by_param / שם מאקרו — '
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

        def _check_machine_limits(cfg: dict[str, Any], path: str) -> None:
            if 'supported' in cfg and cfg['supported'] is not None:
                if not isinstance(cfg['supported'], bool):
                    errors.append(f'{path}supported חייב להיות ערך בוליאני (true/false).')
            if 'max_lock_height' in cfg and cfg['max_lock_height'] is not None:
                val = cfg['max_lock_height']
                if isinstance(val, bool):
                    errors.append(f'{path}max_lock_height חייב להיות מספר חיובי.')
                else:
                    try:
                        if float(str(val).strip().replace(',', '.')) <= 0:
                            errors.append(f'{path}max_lock_height חייב להיות מספר חיובי.')
                    except (ValueError, TypeError):
                        errors.append(f'{path}max_lock_height חייב להיות מספר חיובי.')

        def _check_effect(eff: Any, path: str) -> None:
            if not isinstance(eff, dict):
                errors.append(f'{path} חייב להיות אובייקט JSON (Effect).')
                return
            unknown = set(eff.keys()) - _EFFECT_KEYS
            if unknown:
                errors.append(f'{path}: מפתחות לא מוכרים {sorted(unknown)}.')
            for no_space_key in ('name', 'value', 'suffix'):
                val = eff.get(no_space_key)
                if val is not None and any(ch.isspace() for ch in str(val)):
                    errors.append(f'{path}.{no_space_key}: הערך "{val}" לא יכול להכיל רווחים.')
            if 'order' in eff and eff['order'] is not None:
                try:
                    int(eff['order'])
                except (ValueError, TypeError):
                    errors.append(f'{path}.order חייב להיות מספר שלם.')
            _check_machine_limits(eff, f'{path}.')

        def _walk_config(cfg: dict[str, Any], path: str = '') -> None:
            _check_name_placeholders(cfg.get('name'))
            _check_machine_limits(cfg, path)

            target = cfg.get('target')
            if target is not None and str(target).strip().lower() not in _VALID_TARGETS:
                errors.append(f'{path}target חייב להיות אחד מהערכים: {sorted(_VALID_TARGETS)}.')

            slot = cfg.get('slot')
            if slot is not None:
                try:
                    slot_int = int(slot)
                    if slot_int < 2 or slot_int > 10:
                        errors.append(f'{path}slot חייב להיות בין 2 ל-10.')
                except (ValueError, TypeError):
                    errors.append(f'{path}slot חייב להיות מספר שלם (2–10).')

            by_param = cfg.get('by_param')
            if by_param is not None:
                if not isinstance(by_param, dict):
                    errors.append(f'{path}by_param חייב להיות אובייקט JSON.')
                else:
                    for par_name, mapping in by_param.items():
                        allowed = _get_allowed_keys(par_name)
                        if mapping == 'raw':
                            continue
                        if not isinstance(mapping, dict):
                            errors.append(f'{path}by_param.{par_name} חייב להיות מילון או "raw".')
                            continue
                        for opt_key, eff in mapping.items():
                            if allowed is not None and str(opt_key).strip().upper() not in allowed:
                                errors.append(
                                    f'{path}by_param.{par_name}: האפשרות "{opt_key}" '
                                    f'לא קיימת ברשימת האפשרויות של הקסטומייזר.'
                                )
                            _check_effect(eff, f'{path}by_param.{par_name}["{opt_key}"]')

            mods = cfg.get('modifiers')
            if mods is not None:
                if not isinstance(mods, dict):
                    errors.append(f'{path}modifiers חייב להיות אובייקט JSON.')
                else:
                    for cond_key, mod_cfg in mods.items():
                        if not str(cond_key or '').strip():
                            errors.append(f'{path}modifiers: מפתח תנאי לא יכול להיות ריק.')
                        elif isinstance(mod_cfg, dict):
                            _check_effect(mod_cfg, f'{path}modifiers["{cond_key}"]')
                        elif not isinstance(mod_cfg, str):
                            errors.append(f'{path}modifiers["{cond_key}"] חייב להיות אובייקט JSON או מחרוזת.')

            flags = cfg.get('flags')
            if flags is not None and not isinstance(flags, dict):
                errors.append(f'{path}flags חייב להיות אובייקט JSON.')

            by_family = cfg.get('by_family')
            if by_family is not None:
                if not isinstance(by_family, dict):
                    errors.append(f'{path}by_family חייב להיות אובייקט JSON.')
                else:
                    for fam_key, fam_cfg in by_family.items():
                        if isinstance(fam_cfg, dict):
                            _walk_config(fam_cfg, f'{path}by_family.{fam_key}.')
                        else:
                            errors.append(f'{path}by_family.{fam_key} חייב להיות אובייקט JSON.')

            machines = cfg.get('machines')
            if machines is not None:
                if not isinstance(machines, dict):
                    errors.append(f'{path}machines חייב להיות אובייקט JSON.')
                else:
                    for m_key, m_cfg in machines.items():
                        if isinstance(m_cfg, dict):
                            _walk_config(m_cfg, f'{path}machines.{m_key}.')
                        else:
                            errors.append(f'{path}machines.{m_key} חייב להיות אובייקט JSON.')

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

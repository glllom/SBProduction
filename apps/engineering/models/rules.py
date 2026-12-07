from django.core.exceptions import ValidationError
from django.db import models
from pydantic import ValidationError as PydanticValidationError

from apps.engineering.schemas import EngineeringRulesConfig, deep_merge_rules


def _format_pydantic_error(exc: PydanticValidationError) -> str:
    """מתרגם שגיאות אימות של Pydantic להודעות ברורות בעברית."""
    messages = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get('loc', ()))
        err_type = err.get('type', '')
        if err_type == 'extra_forbidden':
            messages.append(f'שדה לא מוכר "{loc}"')
        elif err_type == 'greater_than_equal':
            limit = err.get('ctx', {}).get('ge', 0)
            messages.append(f'הערך ב-"{loc}" חייב להיות גדול או שווה ל-{limit}')
        elif err_type in ('float_parsing', 'float_type', 'int_parsing', 'int_type'):
            messages.append(f'הערך ב-"{loc}" חייב להיות מספר תקין')
        elif err_type == 'dict_type':
            messages.append(f'הערך ב-"{loc}" חייב להיות אובייקט JSON')
        else:
            msg = err.get('msg', '')
            messages.append(f'{loc}: {msg}' if loc else msg)
    return "; ".join(messages)


class ProductEngineeringRule(models.Model):
    """
    Типизированный JSON конструктива на уровне семейства (1 семейство = 1 запись).
    Корень JSON задаёт базовые правила семейства.
    Частные переопределения для конкретных серий внутри семейства задаются в ключе "models":
        {
            "thickness": 4.2,
            "models": {
                "LINEA": { "thickness": 5.0 },
                "PRIME": { "press_allowance": 3.0 }
            }
        }
    """
    product_family = models.OneToOneField(
        'catalog.ProductFamily',
        on_delete=models.CASCADE,
        related_name='engineering_rule',
        verbose_name='דגם',
    )
    rules = models.JSONField(
        'כללי הנדסה וגיאומטריה (JSON)',
        default=dict,
        blank=True,
        help_text=(
            'מידות ומרווחים בס"מ (ערכים חיוביים). '
            'שורש ה-JSON חל על כל הדגם; לחריגות לפי סדרה הוסף מפתח "models": {"LINEA": {...}}.'
        ),
    )

    class Meta:
        db_table = 'engineering_product_rules'
        verbose_name = 'כלל הנדסי לדגם'
        verbose_name_plural = 'כללים הנדסיים לדגמים'

    def __str__(self):
        if self.product_family_id:
            return f"כלל לדגם: {self.product_family.name}"
        return f"כלל הנדסי #{self.pk}"

    @staticmethod
    def resolve_rules_dict(raw_rules: dict | None, series_name: str | None = None) -> dict:
        """
        Собирает итоговый словарь правил для конкретной серии семейства:
        сначала берёт корень JSON (без ключа 'models'), затем накатывает models[series_name].
        """
        if not isinstance(raw_rules, dict):
            return {}

        base_rules = {k: v for k, v in raw_rules.items() if k != 'models'}
        models_map = raw_rules.get('models')

        if series_name and isinstance(models_map, dict):
            override = models_map.get(series_name)
            if override is None:
                target_upper = str(series_name).strip().upper()
                for key, val in models_map.items():
                    if str(key).strip().upper() == target_upper:
                        override = val
                        break

            if isinstance(override, dict) and override:
                clean_override = {k: v for k, v in override.items() if k != 'models'}
                return deep_merge_rules(base_rules, clean_override)

        return base_rules

    def clean(self):
        super().clean()

        raw_rules = self.rules or {}
        if not isinstance(raw_rules, dict):
            raise ValidationError({'rules': "שדה הכללים חייב להיות אובייקט JSON."})

        base_rules = {k: v for k, v in raw_rules.items() if k != 'models'}
        try:
            EngineeringRulesConfig.model_validate(base_rules)
        except PydanticValidationError as exc:
            raise ValidationError({'rules': f"שגיאה בכללי הבסיס של הדגם: {_format_pydantic_error(exc)}"})

        if 'models' not in raw_rules:
            return

        models_map = raw_rules.get('models')
        if not isinstance(models_map, dict):
            raise ValidationError({'rules': 'המפתח "models" חייב להיות אובייקט JSON (מילון לפי שם סדרה).'})

        from apps.catalog.models import ProductModel, Series

        valid_series_upper = {}
        if self.product_family_id:
            family_series = (
                ProductModel.objects.filter(product_family_id=self.product_family_id)
                .select_related('series')
                .values_list('series__name', flat=True)
                .distinct()
            )
            valid_series_upper = {s.strip().upper(): s for s in family_series if s}

        if not valid_series_upper:
            valid_series_upper = {
                s.strip().upper(): s
                for s in Series.objects.values_list('name', flat=True)
                if s
            }

        for series_key, override in models_map.items():
            key_clean = str(series_key or '').strip()
            if not key_clean or key_clean.upper() not in valid_series_upper:
                allowed = ", ".join(sorted(valid_series_upper.values()))
                raise ValidationError({
                    'rules': f'סדרה לא תקינה תחת "models": "{series_key}". סדרות מותרות לדגם זה: {allowed}'
                })

            if not isinstance(override, dict):
                raise ValidationError({
                    'rules': f'הערך עבור הסדרה "{series_key}" תחת "models" חייב להיות אובייקט JSON.'
                })

            if 'models' in override:
                raise ValidationError({
                    'rules': f'לא ניתן לקנן מפתח "models" בתוך הסדרה "{series_key}".'
                })

            merged = deep_merge_rules(base_rules, override)
            try:
                EngineeringRulesConfig.model_validate(merged)
            except PydanticValidationError as exc:
                raise ValidationError({'rules': f"שגיאה בכללי הבסיס של הדגם: {_format_pydantic_error(exc)}"})

    @classmethod
    def resolve_for_product(cls, product_model) -> EngineeringRulesConfig:
        """Собирает итоговый конструктив модели: корень семейства + models[series.name]."""
        if not product_model:
            return EngineeringRulesConfig()

        family_rule = cls.objects.filter(product_family_id=product_model.product_family_id).first()
        raw_rules = family_rule.rules if (family_rule and family_rule.rules) else {}
        series_name = product_model.series.name if getattr(product_model, 'series_id', None) else None
        merged = cls.resolve_rules_dict(raw_rules, series_name=series_name)
        return EngineeringRulesConfig.model_validate(merged)

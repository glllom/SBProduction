from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from django import forms
from django.contrib import admin
from django.db import models
from django_json_widget.widgets import JSONEditorWidget
from unfold.admin import ModelAdmin, StackedInline, TabularInline

from apps.engineering.models import BOM, ProductEngineeringRule
from .models import (
    Color,
    Customizer,
    Front,
    Hardware,
    Material,
    ProductFamily,
    ProductModel,
    ProductType,
    Series,
)

JSON_FORMFIELD_OVERRIDES: Mapping[type[models.Field[Any, Any]], Mapping[str, Any]] = {
    models.JSONField: {'widget': JSONEditorWidget},
}


@admin.register(ProductType)
class ProductTypeAdmin(ModelAdmin):
    list_display = ('id', 'name', 'code', 'active')
    list_filter = ('active',)
    search_fields = ('name', 'code', 'description')
    fieldsets: ClassVar[Any] = (
        ('מידע כללי', {
            'fields': ('name', 'code', 'description', 'active')
        }),
    )


class FamilyEngineeringRuleInline(StackedInline):
    model = ProductEngineeringRule
    fk_name = 'product_family'
    extra = 0
    max_num = 1
    verbose_name_plural = 'כללים הנדסיים לדגם (JSON)'
    formfield_overrides = JSON_FORMFIELD_OVERRIDES


@admin.register(ProductFamily)
class ProductFamilyAdmin(ModelAdmin):
    list_display = ('id', 'name', 'product_type', 'code', 'active', 'allowed_direction')
    list_select_related = ('product_type',)
    list_filter = ('product_type', 'active', 'supports_split_installation', 'allowed_direction')
    search_fields = ('name', 'code', 'description', 'product_type__code')
    inlines = (FamilyEngineeringRuleInline,)
    fieldsets: ClassVar[Any] = (
        ('מידע כללי', {
            'fields': (
                'product_type', 'name', 'code', 'description',
                'active', 'allowed_direction', 'supports_split_installation', 'has_handle',
            )
        }),
        ('מבנה', {
            'fields': ('has_door', 'has_frame')
        }),
    )
    save_as = True


class FrontInline(TabularInline):
    """Displays the list of fronts directly inside the series form."""
    model = Front
    extra = 1
    fields = ('name', 'code', 'finish_type', 'active')


@admin.register(Series)
class SeriesAdmin(ModelAdmin):
    list_display = ('id', 'name', 'code', 'active')
    list_filter = ('active',)
    search_fields = ('name', 'code', 'description')
    inlines = (FrontInline,)


@admin.register(Front)
class FrontAdmin(ModelAdmin):
    list_display = ('id', 'name', 'code', 'series', 'finish_type', 'active')
    list_select_related = ('series',)
    list_filter = ('series', 'finish_type', 'active')
    search_fields = ('name', 'code', 'description', 'series__code')
    fieldsets: ClassVar[Any] = (
        ('מידע כללי', {
            'fields': ('series', 'name', 'code', 'description', 'active')
        }),
        ('גימור', {
            'fields': ('finish_type',)
        }),
    )


@admin.register(Color)
class FrameColorAdmin(ModelAdmin):
    list_display = ('id', 'name', 'code', 'active')
    list_editable = ('active',)
    list_filter = ('active',)
    search_fields = ('name', 'code', 'description')


@admin.register(Material)
class MaterialAdmin(ModelAdmin):
    list_display = ('id', 'name', 'common_name', 'sku', 'material_type', 'color', 'thickness', 'unit_of_measure')
    list_select_related = ('color',)
    list_filter = ('material_type', 'color')
    search_fields = ('name', 'common_name', 'sku')
    formfield_overrides = JSON_FORMFIELD_OVERRIDES
    fieldsets: ClassVar[Any] = (
        ('מידע כללי', {
            'fields': ('name', 'common_name', 'sku', 'material_type', 'color')
        }),
        ('מידות', {
            'fields': ('thickness', 'length', 'width')
        }),
        ('יחידת מידה ומאפיינים', {
            'fields': ('unit_of_measure', 'properties')
        }),
    )


@admin.register(Hardware)
class HardwareAdmin(ModelAdmin):
    list_display = (
        'id', 'name', 'sku', 'role', 'common_name',
        'rule_tag', 'color', 'active',
    )
    list_select_related = ('color',)
    list_editable = ('active',)
    list_filter = ('role', 'rule_tag', 'active', 'color')
    search_fields = ('name', 'sku', 'common_name', 'description')
    autocomplete_fields = ('color',)
    filter_horizontal = ('product_types', 'product_families', 'product_models', 'components')
    formfield_overrides = JSON_FORMFIELD_OVERRIDES
    save_as = True
    fieldsets: ClassVar[Any] = (
        ('מידע כללי', {
            'fields': (
                ('name', 'sku'),
                ('role', 'common_name'),
                'color',
                ('is_warehouse_item', 'active'),
                'description',
            )
        }),
        ('חוקי חישוב ומאפיינים (מחסן והתאמות)', {
            'fields': (
                'rule_tag',
                'properties',
            )
        }),
        ('תאימות למוצרים', {
            'classes': ('collapse',),
            'fields': ('product_types', 'product_families', 'product_models')
        }),
        ('הרכב (רכיבים)', {
            'classes': ('collapse',),
            'fields': ('components',)
        }),
    )


class BOMInline(StackedInline):
    """Allows editing the BOM directly on the Product page."""
    model = BOM
    can_delete = False
    verbose_name_plural = 'עץ מוצר (BOM)'
    fk_name = 'product'
    formfield_overrides = JSON_FORMFIELD_OVERRIDES
    autocomplete_fields = (
        'covering', 'base', 'filling', 'panel_frame', 'edge', 'casing', 'frame',
        'profile1', 'profile2', 'profile3',
        'other1', 'other2', 'other3', 'other4', 'other5',
        'lock', 'hinges',
        'filling_preset', 'panel_frame_preset', 'base_preset', 'covering_preset',
    )
    filter_horizontal = ('additional',)
    fieldsets: ClassVar[Any] = (
        ('חומרים עיקריים', {
            'fields': (
                ('covering', 'covering_consumption'),
                ('base', 'base_consumption'),
                ('filling', 'filling_consumption'),
                ('panel_frame', 'panel_frame_consumption'),
                ('edge', 'edge_consumption'),
                ('casing', 'casing_consumption'),
                ('frame', 'frame_consumption'),
            )
        }),
        ('פרזול', {
            'fields': ('lock', 'hinges', 'additional')
        }),
        ('פריסטים של פאזל', {
            'classes': ('collapse',),
            'fields': (
                ('panel_frame_preset', 'filling_preset'),
                ('base_preset', 'covering_preset'),
            )
        }),
    )


@admin.register(ProductModel)
class ProductAdmin(ModelAdmin):
    list_display = (
        'id', 'code', 'name', 'product_family', 'series',
        'parent_model', 'active',
    )
    list_select_related = ('product_family__product_type', 'series', 'parent_model')
    list_filter = ('active', 'product_family__product_type', 'product_family', 'series')
    search_fields = ('code', 'name', 'description', 'product_family__code')
    autocomplete_fields = ('parent_model',)
    filter_horizontal = ('required_customizers',)
    save_as = True
    fieldsets: ClassVar[Any] = (
        ('מידע כללי', {
            'fields': ('code', 'name', 'description', 'active')
        }),
        ('סיווג', {
            'fields': ('product_family', 'series', 'parent_model')
        }),
        ('התאמות אישיות', {
            'fields': ('required_customizers',)
        }),
    )
    inlines = (BOMInline,)


class CustomizerAdminForm(forms.ModelForm):
    """
    Admin form for Customizer with a dynamic plugin dropdown populated from
    CustomizerPluginRegistry (new plugins appear without migrations).
    """

    plugin_code = forms.ChoiceField(
        label='פלאגין עיבוד (Plugin)',
        required=False,
        help_text='בחרו פלאגין רק אם נדרש חישוב מיוחד (דלת כפולה, קנט עץ, הלבשות וכו׳). אחרת השאירו ריק.',
    )

    class Meta:
        model = Customizer
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from apps.production.engine.plugins import CustomizerPluginRegistry

        plugin_choices = list(CustomizerPluginRegistry.choices(include_empty=True))
        current_plugin = getattr(self.instance, 'plugin_code', '') or ''
        if current_plugin and current_plugin not in {c[0] for c in plugin_choices}:
            plugin_choices.append((current_plugin, f"{current_plugin} (לא רשום)"))
        self.fields['plugin_code'].choices = plugin_choices


@admin.register(Customizer)
class CustomizerAdmin(ModelAdmin):
    form = CustomizerAdminForm
    list_display = (
        'id', 'code', 'name', 'tag', 'plugin_code', 'hidden_in_sales',
        'outward_replacement', 'active', 'hardware',
    )
    list_select_related = ('hardware', 'outward_replacement')
    list_filter = ('active', 'hidden_in_sales', 'plugin_code', 'tag')
    search_fields = ('code', 'name', 'tag', 'plugin_code', 'description')
    autocomplete_fields = ('hardware', 'outward_replacement')
    filter_horizontal = ('product_types', 'product_families', 'product_models')
    formfield_overrides = JSON_FORMFIELD_OVERRIDES
    save_as = True
    fieldsets: ClassVar[Any] = (
        ('מידע כללי', {
            'fields': (
                'code', 'name', 'description',
                'active', 'hidden_in_sales',
                ('tag', 'plugin_code'),
                'outward_replacement',
            )
        }),
        ('שיוך לקטלוג (ריק = גלובלי)', {
            'classes': ('collapse',),
            'fields': ('product_types', 'product_families', 'product_models')
        }),
        ('פרזול ו-BOM', {
            'fields': ('hardware', 'bom_overrides')
        }),
        ('פרמטר 1', {
            'classes': ('collapse',),
            'fields': ('par1_label', 'par1_required', 'par1_value', 'par1_hint', 'par1_options'),
        }),
        ('פרמטר 2', {
            'classes': ('collapse',),
            'fields': ('par2_label', 'par2_required', 'par2_value', 'par2_hint', 'par2_options'),
        }),
        ('פרמטר 3', {
            'classes': ('collapse',),
            'fields': ('par3_label', 'par3_required', 'par3_value', 'par3_hint', 'par3_options'),
        }),
        ('פרמטר 4', {
            'classes': ('collapse',),
            'fields': ('par4_label', 'par4_required', 'par4_value', 'par4_hint', 'par4_options'),
        }),
        ('פרמטר 5', {
            'classes': ('collapse',),
            'fields': ('par5_label', 'par5_required', 'par5_value', 'par5_hint', 'par5_options'),
        }),
    )

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import models
from django.views.generic import ListView
from rest_framework import permissions, serializers, viewsets

from .models import ProductFamily, Series, ProductModel, Customizer, Front, Material
from .serializers import (
    SeriesSerializer,
    FrontSerializer,
    MaterialSerializer,
    ProductFamilySerializer,
    ProductModelSerializer,
    CustomizerSerializer,
)


class SeriesViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Series.objects.filter(active=True).order_by('name')
    serializer_class = SeriesSerializer
    permission_classes = [permissions.IsAuthenticated]


class FrontViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Front.objects.filter(active=True)
    serializer_class = FrontSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        series_id = self.request.query_params.get('series')
        if series_id:
            queryset = queryset.filter(series_id=series_id)
        return queryset.order_by('name')


def _frame_display_label(material: Material) -> str:
    """Returns 'common_name color' label for a frame Material."""
    base = (getattr(material, 'common_name', None) or '').strip() or material.name
    color = getattr(material, 'color', None)
    color_str = str(color).strip() if color else ''
    if color_str and color_str.lower() not in base.lower():
        return f'{base} {color_str}'
    return base


class FrameColorSerializer(MaterialSerializer):
    name = serializers.SerializerMethodField()

    def get_name(self, obj: Material) -> str:
        return _frame_display_label(obj)


class FrameColorViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Material.objects.all()
    serializer_class = FrameColorSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        product_id = self.request.query_params.get('product') or self.request.query_params.get('product_id')
        series_id = self.request.query_params.get('series')
        family_id = self.request.query_params.get('family')

        qs = Material.objects.none()
        if product_id:
            product = ProductModel.objects.filter(id=product_id).first()
            if product:
                qs = product.available_frames
        elif series_id and family_id:
            products = list(ProductModel.objects.filter(series_id=series_id, product_family_id=family_id)[:2])
            if len(products) == 1:
                qs = products[0].available_frames
            else:
                series = Series.objects.filter(id=series_id).first()
                if series:
                    qs = series.available_frames
        elif series_id:
            series = Series.objects.filter(id=series_id).first()
            if series:
                qs = series.available_frames

        selected_raw = self.request.query_params.get('selected')
        try:
            selected_id = int(str(selected_raw)) if selected_raw else None
        except (ValueError, TypeError):
            selected_id = None

        has_color_fk = any(f.name == 'color' and f.is_relation for f in Material._meta.fields)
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


class ProductFamilyViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ProductFamily.objects.filter(active=True)
    serializer_class = ProductFamilySerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        type_id = self.request.query_params.get('type')
        if type_id:
            queryset = queryset.filter(product_type_id=type_id)
        return queryset.order_by('name')


class ProductModelViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ProductModel.objects.filter(active=True)
    serializer_class = ProductModelSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        series_id = self.request.query_params.get('series')
        family_id = self.request.query_params.get('family')
        if series_id:
            queryset = queryset.filter(series_id=series_id)
        if family_id:
            queryset = queryset.filter(product_family_id=family_id)
        return queryset.order_by('name')


class CustomizerViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Customizer.objects.filter(active=True, hidden_in_sales=False)
    serializer_class = CustomizerSerializer
    permission_classes = [permissions.IsAuthenticated]

    @staticmethod
    def _parse_int(value: str | None) -> int | None:
        if not value:
            return None
        try:
            return int(str(value).strip())
        except (ValueError, TypeError):
            return None

    def get_queryset(self):
        queryset = super().get_queryset()
        search = self.request.query_params.get('search')
        product_model_id = self._parse_int(self.request.query_params.get('product_model'))
        product_family_id = self._parse_int(self.request.query_params.get('product_family'))
        product_type_id = self._parse_int(self.request.query_params.get('product_type'))

        if product_model_id or product_family_id or product_type_id:
            hierarchy_filter = models.Q(
                product_models__isnull=True,
                product_families__isnull=True,
                product_types__isnull=True,
            )
            if product_model_id:
                pm = (
                    ProductModel.objects
                    .select_related('product_family')
                    .filter(id=product_model_id)
                    .first()
                )
                if pm:
                    model_ids = [pm.id]
                    if pm.parent_model_id:
                        model_ids.append(pm.parent_model_id)
                    hierarchy_filter |= models.Q(product_models__id__in=model_ids)
                    hierarchy_filter |= models.Q(product_families=pm.product_family)
                    hierarchy_filter |= models.Q(product_types=pm.product_family.product_type)
            elif product_family_id:
                hierarchy_filter |= models.Q(product_families__id=product_family_id)
                pf = ProductFamily.objects.filter(id=product_family_id).first()
                if pf:
                    hierarchy_filter |= models.Q(product_types=pf.product_type)
            elif product_type_id:
                hierarchy_filter |= models.Q(product_types__id=product_type_id)

            queryset = queryset.filter(hierarchy_filter).distinct()

        if search:
            queryset = queryset.filter(
                models.Q(name__icontains=search) | models.Q(code__icontains=search)
            )
        return queryset.order_by('tag', 'code')
    

class FamilyListView(LoginRequiredMixin, ListView):
    model = ProductFamily
    template_name = 'catalog/family_list.html'
    context_object_name = 'families'


class SeriesListView(LoginRequiredMixin, ListView):
    model = Series
    template_name = 'catalog/series_list.html'
    context_object_name = 'series'


class ModelListView(LoginRequiredMixin, ListView):
    model = ProductModel
    template_name = 'catalog/model_list.html'
    context_object_name = 'models'


class CustomizerListView(LoginRequiredMixin, ListView):
    model = Customizer
    template_name = 'catalog/customizer_list.html'
    context_object_name = 'customizers'

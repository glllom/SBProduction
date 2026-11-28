from __future__ import annotations

import json
from typing import Any, Dict, List

from django.contrib.admin.views.decorators import staff_member_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_POST

from apps.catalog.models import Customizer
from apps.engineering.models import (
    CustomizerPuzzleMapping,
    PuzzleBlockPrototype,
    PuzzlePreset,
)
from apps.engineering.svg_patterns import get_all_svg_patterns


def _normalize_blocks_config(raw: Any) -> Dict[str, List[Dict[str, Any]]]:
    """Приводит blocks_config к единому виду {'face': [...], 'sandwich': [...]}."""
    result: Dict[str, List[Dict[str, Any]]] = {'face': [], 'sandwich': []}
    if isinstance(raw, dict):
        for view in ('face', 'sandwich'):
            items = raw.get(view, [])
            if isinstance(items, list):
                result[view] = [dict(b) for b in items if isinstance(b, dict)]
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            view = item.get('view')
            if view in ('face', 'sandwich'):
                clean = {k: v for k, v in item.items() if k != 'view'}
                result[view].append(clean)
    return result


def _serialize_prototype(p: PuzzleBlockPrototype) -> Dict[str, Any]:
    return {
        'id': p.id,
        'code': p.code,
        'name': p.name,
        'fill_type': p.fill_type,
        'fill_color': p.fill_color,
        'pattern_svg': p.pattern_svg or '',
        'border_color': p.border_color,
        'border_width': p.border_width,
        'border_dasharray': p.border_dasharray or '',
        'opacity': p.opacity,
        'default_text_color': p.default_text_color,
        'default_font_size': p.default_font_size,
    }


def _serialize_preset(preset: PuzzlePreset, customizer_ids: List[int]) -> Dict[str, Any]:
    return {
        'id': preset.id,
        'name': preset.name,
        'description': preset.description or '',
        'blocks_config': _normalize_blocks_config(preset.blocks_config),
        'customizer_ids': customizer_ids,
    }


def _serialize_customizer(c: Customizer) -> Dict[str, Any]:
    params = []
    for i in range(1, 6):
        label = str(getattr(c, f'par{i}_label', '') or '').strip()
        default_val = getattr(c, f'par{i}_value', None)
        default_str = '' if default_val is None else str(default_val).strip()
        if label or default_str:
            params.append({
                'key': f'p{i}',
                'label': label or f'פרמטר {i}',
                'default': default_str,
            })
    return {
        'id': c.id,
        'code': c.code,
        'name': c.name,
        'params': params,
    }


def _clean_number_or_formula(val: Any, default: Any = 0) -> Any:
    if val is None or val == '':
        return default
    if isinstance(val, (int, float)):
        return int(val) if float(val).is_integer() else round(float(val), 2)
    s = str(val).strip()
    if not s:
        return default
    try:
        num = float(s)
        return int(num) if num.is_integer() else round(num, 2)
    except ValueError:
        return s


def _sanitize_block(raw: Dict[str, Any]) -> Dict[str, Any]:
    block: Dict[str, Any] = {
        'component': str(raw.get('component', '')).strip(),
        'x': _clean_number_or_formula(raw.get('x'), 0),
        'y': _clean_number_or_formula(raw.get('y'), 0),
        'w': _clean_number_or_formula(raw.get('w'), 10),
        'h': _clean_number_or_formula(raw.get('h'), 10),
        'order': int(float(raw.get('order', 10) or 10)),
    }

    text = str(raw.get('text') or '')
    if text:
        block['text'] = text

    for coord in ('text_x', 'text_y'):
        val = raw.get(coord)
        if val not in (None, ''):
            block[coord] = _clean_number_or_formula(val, None)

    if raw.get('font_size') not in (None, ''):
        block['font_size'] = int(float(raw['font_size']))

    for str_key in ('fill_color', 'border_color', 'text_color', 'text_param'):
        val = str(raw.get(str_key) or '').strip()
        if val:
            block[str_key] = val

    for float_key in ('border_width', 'opacity'):
        val = raw.get(float_key)
        if val not in (None, ''):
            block[float_key] = round(float(val), 2)

    return block


@staff_member_required
def puzzle_studio_view(request):
    patterns = get_all_svg_patterns()
    prototypes = list(PuzzleBlockPrototype.objects.all().order_by('name'))

    mappings_by_preset: Dict[int, List[int]] = {}
    for m in CustomizerPuzzleMapping.objects.filter(preset__isnull=False).values('preset_id', 'customizer_id'):
        mappings_by_preset.setdefault(m['preset_id'], []).append(m['customizer_id'])

    presets = [
        _serialize_preset(pr, mappings_by_preset.get(pr.id, []))
        for pr in PuzzlePreset.objects.all().order_by('name')
    ]
    customizers = [
        _serialize_customizer(c)
        for c in Customizer.objects.all().order_by('name')
    ]

    initial_preset_id = request.GET.get('preset')
    try:
        initial_preset_id_int = int(initial_preset_id) if initial_preset_id else None
    except ValueError:
        initial_preset_id_int = None

    bootstrap = {
        'initial_preset_id': initial_preset_id_int,
        'patterns': [
            {'name': p.name, 'title': p.title}
            for p in patterns
        ],
        'prototypes': [_serialize_prototype(p) for p in prototypes],
        'presets': presets,
        'customizers': customizers,
    }

    return render(
        request,
        'production/puzzle_studio.html',
        {
            'svg_patterns': patterns,
            'studio_bootstrap': bootstrap,
        },
    )


@staff_member_required
@require_POST
def puzzle_preset_save_api(request):
    try:
        payload = json.loads(request.body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'JSON לא תקין'}, status=400)

    preset_id = payload.get('id')
    name = str(payload.get('name') or '').strip()
    description = str(payload.get('description') or '').strip()
    raw_blocks = _normalize_blocks_config(payload.get('blocks_config'))
    customizer_ids_raw = payload.get('customizer_ids')

    if not name:
        return JsonResponse({'ok': False, 'error': 'יש להזין שם לפריסט.'}, status=400)

    dup_qs = PuzzlePreset.objects.filter(name=name)
    if preset_id:
        dup_qs = dup_qs.exclude(pk=preset_id)
    if dup_qs.exists():
        return JsonResponse({'ok': False, 'error': f'פריסט בשם "{name}" כבר קיים.'}, status=400)

    clean_blocks = {
        'face': [_sanitize_block(b) for b in raw_blocks['face'] if b.get('component')],
        'sandwich': [_sanitize_block(b) for b in raw_blocks['sandwich'] if b.get('component')],
    }

    with transaction.atomic():
        if preset_id:
            preset = get_object_or_404(PuzzlePreset, pk=preset_id)
            preset.name = name
            preset.description = description
            preset.blocks_config = clean_blocks
            preset.save()
        else:
            preset = PuzzlePreset.objects.create(
                name=name,
                description=description,
                blocks_config=clean_blocks,
            )

        if isinstance(customizer_ids_raw, list):
            target_ids = {int(cid) for cid in customizer_ids_raw if str(cid).isdigit()}
            # Отвязываем те, что сняли с этого пресета
            CustomizerPuzzleMapping.objects.filter(preset=preset).exclude(
                customizer_id__in=target_ids
            ).update(preset=None)
            # Привязываем выбранные
            for cid in target_ids:
                CustomizerPuzzleMapping.objects.update_or_create(
                    customizer_id=cid,
                    defaults={'preset': preset},
                )

    linked_ids = list(
        CustomizerPuzzleMapping.objects.filter(preset=preset).values_list('customizer_id', flat=True)
    )
    return JsonResponse({
        'ok': True,
        'preset': _serialize_preset(preset, linked_ids),
    })


@staff_member_required
@require_POST
def puzzle_preset_delete_api(request, pk: int):
    preset = get_object_or_404(PuzzlePreset, pk=pk)
    preset.delete()
    return JsonResponse({'ok': True, 'deleted_id': pk})


@staff_member_required
@require_POST
def puzzle_prototype_save_api(request):
    try:
        payload = json.loads(request.body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'JSON לא תקין'}, status=400)

    proto_id = payload.get('id')
    code = str(payload.get('code') or '').strip()
    name = str(payload.get('name') or '').strip()

    if not code or not name:
        return JsonResponse({'ok': False, 'error': 'קוד ושם הם שדות חובה.'}, status=400)

    dup_qs = PuzzleBlockPrototype.objects.filter(code=code)
    if proto_id:
        dup_qs = dup_qs.exclude(pk=proto_id)
    if dup_qs.exists():
        return JsonResponse({'ok': False, 'error': f'קוד "{code}" כבר בשימוש.'}, status=400)

    fill_type = payload.get('fill_type')
    if fill_type not in (PuzzleBlockPrototype.FillType.SOLID, PuzzleBlockPrototype.FillType.PATTERN):
        fill_type = PuzzleBlockPrototype.FillType.SOLID

    defaults = {
        'code': code,
        'name': name,
        'fill_type': fill_type,
        'fill_color': str(payload.get('fill_color') or '#fab005').strip(),
        'pattern_svg': str(payload.get('pattern_svg') or '').strip() if fill_type == 'PATTERN' else '',
        'border_color': str(payload.get('border_color') or '#000000').strip(),
        'border_width': float(payload.get('border_width', 1.0) or 0),
        'border_dasharray': str(payload.get('border_dasharray') or '').strip(),
        'opacity': max(0.0, min(1.0, float(payload.get('opacity', 1.0)))),
        'default_text_color': str(payload.get('default_text_color') or '#000000').strip(),
        'default_font_size': int(float(payload.get('default_font_size', 11) or 11)),
    }

    if proto_id:
        proto = get_object_or_404(PuzzleBlockPrototype, pk=proto_id)
        for k, v in defaults.items():
            setattr(proto, k, v)
        proto.save()
    else:
        proto = PuzzleBlockPrototype.objects.create(**defaults)

    return JsonResponse({'ok': True, 'prototype': _serialize_prototype(proto)})

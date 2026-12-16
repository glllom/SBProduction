"""
SCM Accord CNC machine drivers (apps.production.cnc.accord):
  - ACCORD_STD:    library mode (path by family, lock, and hinge)
  - ACCORD_CUSTOM: manual project mode (path by order number and group index)
"""

from __future__ import annotations

from abc import abstractmethod
from typing import Any, ClassVar

from apps.production.models import DoorLabel
from .registry import BaseMachineDriver, MachineContext, register_machine


def _fmt(val: Any, default: str = '0') -> str:
    if val is None or val == '':
        return default
    if isinstance(val, bool):
        return '1' if val else '0'
    if isinstance(val, (int, float)):
        return f'{val:g}'
    return str(val).strip() or default


def _cm_to_mm_str(val: float | None) -> str:
    if val is None:
        return '0'
    return _fmt(round(float(val) * 10.0, 2))


def _ensure_ext(path: str, ext: str = '.pgm') -> str:
    return path if path.lower().endswith(ext.lower()) else f'{path}{ext}'


class _BaseAccordDriver(BaseMachineDriver):
    """Shared QR payload builder for all SCM Accord modes."""

    FILE_EXT: ClassVar[str] = '.pgm'
    QR_PREFIX: ClassVar[str] = '/'
    QR_SUFFIX: ClassVar[str] = '+'

    def _collect_customizer_kv_pairs(
            self,
            ctx: MachineContext,
            customizer_entries: list[tuple[Any, Any]],
            family_code: str,
    ) -> list[tuple[str, str]]:
        """Builds (key, value) pairs for active auxiliary customizers on Accord."""
        pairs: list[tuple[str, str]] = []
        seen_keys: set[str] = set()

        for cmf, gc in customizer_entries:
            if self._is_hardware_role_macro(cmf, ctx):
                continue

            kv = self.resolve_customizer_kv(ctx, cmf, gc, family_code=family_code)
            if not kv:
                continue

            key, val_str = kv
            key_norm = key.lower()
            if key_norm in seen_keys:
                if ctx.state:
                    ctx.state.add_error(
                        f"{self.code}: התנגשות בפרמטר כפול '{key}' (דלת מס' {ctx.item_mark})"
                    )
                continue

            seen_keys.add(key_norm)
            pairs.append((key, val_str))

        return pairs

    def build_qr_payload(self, ctx: MachineContext) -> str:
        family_code = self._resolve_family_code(ctx)
        customizer_entries = self._collect_customizer_entries(ctx)

        file_path = self._build_file_path(ctx, family_code, customizer_entries)

        dimensions = [
            f'DX{_fmt(ctx.height_mm)}',
            f'DY{_fmt(ctx.width_mm)}',
            f'DZ{_fmt(ctx.thickness_mm)}',
        ]
        if (
                ctx.width_bottom_mm is not None
                and ctx.width_bottom_mm > 0
                and round(float(ctx.width_bottom_mm), 2) != round(float(ctx.width_mm or 0), 2)
        ):
            dimensions.append(f'bDY={_fmt(ctx.width_bottom_mm)}')

        parts = [file_path, *dimensions]

        if ctx.label_type == DoorLabel.LabelType.FINISHING:
            lock_val = self._resolve_lock_height_mm(ctx)
            hinge_vals = self._resolve_hinge_heights_mm(ctx)
            en_val = self._resolve_engraving_param(ctx, family_code)
            custom_kv = self._collect_customizer_kv_pairs(ctx, customizer_entries, family_code)

            parts.append(f'lock={lock_val}')
            parts.extend(f'h{i + 1}={val}' for i, val in enumerate(hinge_vals))
            if en_val and en_val != '0':
                parts.append(f'en={en_val}')
            for key, val in custom_kv:
                parts.append(f'{key}={val}')

        payload = ' '.join(parts)
        return f'{self.QR_PREFIX}{payload}{self.QR_SUFFIX}'

    @abstractmethod
    def _build_file_path(
            self,
            ctx: MachineContext,
            family_code: str,
            customizer_entries: list[tuple[Any, Any]],
    ) -> str:
        raise NotImplementedError

    @staticmethod
    def _resolve_family_code(ctx: MachineContext) -> str:
        code = str(ctx.draft.get('product_family_code') or '').strip()
        if not code and ctx.state:
            product = getattr(ctx.state, 'product', None)
            family = getattr(product, 'product_family', None) if product else None
            code = str(getattr(family, 'code', '') or '').strip()
        return code or '0'

    @staticmethod
    def _resolve_leaf_suffix(ctx: MachineContext) -> str:
        if ctx.leaf_role == DoorLabel.LeafRole.ACTIVE:
            return '_dbl1'
        if ctx.leaf_role == DoorLabel.LeafRole.PASSIVE:
            return '_dbl2'
        return ''

    def _resolve_direction(self, ctx: MachineContext) -> str:
        item = getattr(ctx.state, 'item', None) if ctx.state else None
        base_candidates = (
            getattr(ctx.spec, 'direction_code', ''),
            getattr(ctx.spec, 'direction', ''),
            getattr(item, 'direction', ''),
        )

        direction = ''
        from_draft = False
        for raw in base_candidates:
            val = str(raw or '').strip().upper()
            if val in ('L', 'LEFT', 'שמאל'):
                direction = 'L'
                break
            if val in ('R', 'RIGHT', 'ימין'):
                direction = 'R'
                break

        if not direction:
            draft_val = str(ctx.draft.get('direction', '') or '').strip().upper()
            if draft_val in ('L', 'LEFT', 'שמאל'):
                direction = 'L'
                from_draft = True
            elif draft_val in ('R', 'RIGHT', 'ימין'):
                direction = 'R'
                from_draft = True

        if not direction:
            if ctx.state:
                ctx.state.add_error(
                    f"{self.label or self.code}: לא הוגדר כיוון פתיחה (L/R) לדלת מס' {ctx.item_mark}"
                )
            return ''

        if ctx.leaf_role == DoorLabel.LeafRole.PASSIVE and not from_draft:
            direction = 'R' if direction == 'L' else 'L'

        return direction

    @staticmethod
    def _resolve_lock_height_mm(ctx: MachineContext) -> str:
        has_lock = ctx.spec is None or bool(getattr(ctx.spec, 'lock_id', None))
        if not has_lock or ctx.lock_height is None:
            return '0'

        lock_mm = round(float(ctx.lock_height) * 10.0, 2)
        if lock_mm < 0 and ctx.height_mm:
            lock_mm = round(float(ctx.height_mm) + lock_mm, 2)
        return _fmt(lock_mm)

    @staticmethod
    def _resolve_hinge_heights_mm(ctx: MachineContext) -> list[str]:
        hinges = [_cm_to_mm_str(h) for h in list(ctx.hinge_heights or [])[:5]]
        while len(hinges) < 5:
            hinges.append('0')
        return hinges

    def _resolve_engraving_param(self, ctx: MachineContext, family_code: str) -> str:
        front_obj = ctx.macros.get('front')
        if hasattr(front_obj, 'get_param'):
            raw = self._get_macro_name(front_obj, family_code=family_code)
        else:
            raw = front_obj or ctx.draft.get('front_program_code') or ''
        return _fmt(raw)


@register_machine('ACCORD_STD', label='Accord (ספרייה)')
class AccordStandardDriver(_BaseAccordDriver):
    """SCM Accord library mode."""

    ROOT_DIR: ClassVar[str] = '\\'
    CLEANING_ROOT: ClassVar[str] = r'\cleaning'
    NO_MACRO_FALLBACK: ClassVar[str] = '0'

    def _build_file_path(
            self,
            ctx: MachineContext,
            family_code: str,
            customizer_entries: list[tuple[Any, Any]],
    ) -> str:
        if ctx.label_type in (DoorLabel.LabelType.PRE_ROUGHING, DoorLabel.LabelType.ROUGHING) and ctx.cnc_program:
            cleaning_root = self.CLEANING_ROOT.rstrip('\\')
            prog = _ensure_ext(ctx.cnc_program.strip().lstrip('\\'), self.FILE_EXT)
            return f'{cleaning_root}\\{prog}'

        root = self.ROOT_DIR.rstrip('\\')

        lock_code = self.resolve_lock_macro_name(ctx, customizer_entries, family_code=family_code)
        lock_dir = lock_code or self.NO_MACRO_FALLBACK

        hinge_code = self.resolve_hinge_macro_name(ctx, customizer_entries, family_code=family_code)
        hinge_dir = hinge_code or self.NO_MACRO_FALLBACK

        leaf_suffix = self._resolve_leaf_suffix(ctx)
        direction = self._resolve_direction(ctx) or '0'

        file_name = f'{family_code}_{lock_dir}_{hinge_dir}{leaf_suffix}_{direction}{self.FILE_EXT}'
        return f'{root}\\{family_code}\\{lock_dir}\\{hinge_dir}\\{file_name}'


@register_machine('ACCORD_CUSTOM', label='Accord (פרויקט ידני)')
class AccordCustomDriver(_BaseAccordDriver):
    """SCM Accord manual project mode (special detail) keyed by order group index."""

    fallback_machine: ClassVar[str] = 'ACCORD_STD'
    PROJECTS_ROOT: ClassVar[str] = r'\PROJECTS'

    def _build_file_path(
            self,
            ctx: MachineContext,
            family_code: str,
            customizer_entries: list[tuple[Any, Any]],
    ) -> str:
        _ = (family_code, customizer_entries)
        root = self.PROJECTS_ROOT.rstrip('\\')
        group_num = self._resolve_group_number(ctx)
        leaf_suffix = self._resolve_leaf_suffix(ctx)
        direction = self._resolve_direction(ctx)
        dir_suffix = f'_{direction}' if direction else ''
        return f'{root}\\{ctx.order_number}\\g{group_num}{leaf_suffix}{dir_suffix}{self.FILE_EXT}'

    @staticmethod
    def _resolve_group_number(ctx: MachineContext) -> int:
        state = ctx.state
        group = getattr(state, 'group', None) if state else None
        order = getattr(state, 'order', None) if state else None

        if not group:
            return 1
        if not order:
            return int(group.id or 1)

        group_map = getattr(ctx.cache, '_order_group_numbers', None) if ctx.cache is not None else None
        if not isinstance(group_map, dict):
            prefetched = getattr(order, '_prefetched_objects_cache', {}) or {}
            if 'groups' in prefetched:
                group_ids = [g.id for g in sorted(prefetched['groups'], key=lambda g: g.id)]
            else:
                group_ids = list(order.groups.order_by('id').values_list('id', flat=True))

            group_map = {gid: idx for idx, gid in enumerate(group_ids, start=1)}
            if ctx.cache is not None:
                setattr(ctx.cache, '_order_group_numbers', group_map)

        return group_map.get(group.id, 1)

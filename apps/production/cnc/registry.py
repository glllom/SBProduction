"""
CNC machine driver registry and base contract (apps.production.cnc.registry).

Decouples label generation (DoorLabelGenerator) and CNC file exports from
specific machine models. Machine-specific QR syntax and file generators live
as independent drivers inside apps/production/cnc/.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar

from django.core.exceptions import ObjectDoesNotExist

from apps.production.registry_utils import autodiscover_package

if TYPE_CHECKING:
    from apps.production.library import LibraryBuildScope

_PLACEHOLDER_RE = re.compile(r'\{(par[1-5]|value)\}')
_PAR_NAME_RE = re.compile(r'^par([1-5])$')

TDriver = TypeVar('TDriver', bound='BaseMachineDriver')


@dataclass(frozen=True)
class MachineContext:
    order_number: str
    item_mark: str
    label_type: int
    leaf_role: int

    width_mm: float
    height_mm: float
    thickness_mm: float
    width_bottom_mm: float | None = None

    edge_type: str = 'STANDARD'
    rebate: bool = False
    cnc_program: str = ''

    lock_height: float | None = None
    hinge_heights: list[float] = field(default_factory=list)
    engraving_data: dict[str, Any] = field(default_factory=dict)

    spec: Any = None
    draft: dict[str, Any] = field(default_factory=dict)
    macros: dict[str, Any] = field(default_factory=dict)
    state: Any = None
    cache: Any = None


class BaseMachineDriver(ABC):
    """
    Base interface for a CNC machine driver.

    Each driver must implement build_qr_payload() for BarTender labels and may
    optionally override generate_files() and build_library().
    """

    code: ClassVar[str] = ''
    label: ClassVar[str] = ''
    fallback_machine: ClassVar[str] = ''
    supports_library: ClassVar[bool] = False

    @abstractmethod
    def build_qr_payload(self, ctx: MachineContext) -> str:
        """Builds the QR payload string for a specific label operation (0, 1, or 2)."""
        raise NotImplementedError

    def generate_files(self, order: Any, specs: list[Any]) -> dict[str, bytes]:
        _ = (order, specs)
        return {}

    def build_library(self, scope: LibraryBuildScope) -> Iterator[tuple[str, bytes]]:
        raise NotImplementedError(
            f"CNC driver '{self.code}' does not implement library generation (build_library)."
        )

    # ------------------------------------------------------------------
    # Unified config readers
    # ------------------------------------------------------------------

    def _get_config(self, obj: Any, family_code: str = '') -> dict[str, Any]:
        if not obj or not hasattr(obj, 'get_effective_config'):
            return {}
        return obj.get_effective_config(
            machine=self.code,
            family_code=family_code,
            fallback_machine=self.fallback_machine,
        )

    def _get_param(self, obj: Any, key: str, family_code: str = '', default: Any = None) -> Any:
        if not obj or not hasattr(obj, 'get_param'):
            return default
        return obj.get_param(
            self.code,
            key,
            family_code=family_code,
            default=default,
            fallback_machine=self.fallback_machine,
        )

    def _get_macro_name(self, obj: Any, family_code: str = '') -> str:
        if not obj:
            return ''
        val = self._get_param(obj, 'name', family_code=family_code)
        if val is None or val == '':
            val = getattr(obj, 'file_name', '') or ''
        return str(val).strip()

    def _is_macro_enabled(self, obj: Any, family_code: str = '') -> bool:
        return self._get_param(obj, 'enabled', family_code=family_code, default=True) is not False

    def _get_target(self, cmf: Any, family_code: str = '') -> str:
        return str(self._get_param(cmf, 'target', family_code=family_code, default='self') or 'self').strip().lower()

    @staticmethod
    def _is_hardware_role_macro(cmf: Any, ctx: MachineContext) -> bool:
        """Returns True if this macro drives the lock or hinge slot rather than an auxiliary op."""
        lock_macro = ctx.macros.get('lock')
        hinge_macro = ctx.macros.get('hinge')
        if (lock_macro and cmf.id == lock_macro.id) or (hinge_macro and cmf.id == hinge_macro.id):
            return True
        cust = getattr(cmf, 'customizer', None)
        hw = getattr(cust, 'hardware', None) if cust else None
        return bool(hw and getattr(hw, 'role', None) in ('LOCK', 'HINGE'))

    @staticmethod
    def _collect_customizer_entries(ctx: MachineContext) -> list[tuple[Any, Any]]:
        """Returns pairs of (CustomizerProductionData, OrderItemsGroupCustomizer | None)."""
        state = ctx.state
        if not state:
            return []

        cached_map = getattr(ctx.cache, 'customizer_macros', None) if ctx.cache else None
        pairs: list[tuple[Any, Any]] = []
        seen_ids: set[int] = set()

        def _get_cmf(cust: Any) -> Any:
            if isinstance(cached_map, dict):
                return cached_map.get(cust.id)
            try:
                return cust.production_data
            except ObjectDoesNotExist:
                return None

        for gc in getattr(state, 'customizers', None) or []:
            cust = getattr(gc, 'customizer', None)
            if not cust or cust.id in seen_ids:
                continue
            seen_ids.add(cust.id)
            cmf = _get_cmf(cust)
            if cmf is not None:
                pairs.append((cmf, gc))

        product = getattr(state, 'product', None)
        if product and ctx.cache:
            req_map = getattr(ctx.cache, 'required_customizers_by_product', None) or {}
            for cust in req_map.get(product.id, []):
                if cust.id in seen_ids:
                    continue
                seen_ids.add(cust.id)
                cmf = _get_cmf(cust)
                if cmf is not None:
                    pairs.append((cmf, None))

        return pairs

    @staticmethod
    def _collect_door_conditions(ctx: MachineContext) -> list[str]:
        """Collects all active condition keys for modifiers: door state, paint, lock mode, handle traits."""
        conditions: list[str] = []
        if ctx.state and hasattr(ctx.state, 'get_active_conditions'):
            conditions.extend(ctx.state.get_active_conditions())
        if ctx.draft.get('is_paint'):
            conditions.append('paint')
        lock_mode = str(getattr(ctx.state, 'lock_mode', '') or '').strip() if ctx.state else ''
        if lock_mode:
            conditions.append(f'lock_mode:{lock_mode}')
        handle_hw = ctx.macros.get('handle')
        if handle_hw and hasattr(handle_hw, 'get_traits'):
            for trait in handle_hw.get_traits():
                conditions.append(f'handle:{trait}')
        return list(dict.fromkeys(c.strip().lower() for c in conditions if str(c or '').strip()))
    
    @staticmethod
    def _match_dict_key(mapping: dict[str, Any], value: str) -> tuple[bool, Any]:
        if value in mapping:
            return True, mapping[value]
        target = value.strip().upper()
        for k, v in mapping.items():
            if str(k).strip().upper() == target:
                return True, v
        return False, None

    def _get_dropdown_param_value(
            self,
            ctx: MachineContext,
            cmf: Any,
            gc: Any,
            par_name: str,
            required: bool = True,
    ) -> str | None:
        """Reads par1..par5 and ensures the parameter uses a closed option list (parN_options)."""
        m = _PAR_NAME_RE.match(str(par_name or '').strip())
        if not m:
            if ctx.state:
                ctx.state.add_error(f"{self.code}: שם פרמטר לא תקין '{par_name}'")
            return None

        par_num = int(m.group(1))
        cust = getattr(cmf, 'customizer', None) or (getattr(gc, 'customizer', None) if gc else None)
        cust_label = getattr(cust, 'name', None) or getattr(cmf, 'file_name', '') or str(cmf)

        options = cust.get_parameter_options(par_num) if cust else []
        if not options:
            if ctx.state:
                ctx.state.add_error(
                    f"{self.code}: לפרמטר {par_name} ב-'{cust_label}' אין רשימת בחירה סגורה"
                )
            return None

        raw_val = getattr(gc, par_name, None) if gc is not None else None
        if raw_val in (None, '') and cust is not None:
            raw_val = getattr(cust, f'{par_name}_value', None)

        val_str = str(raw_val).strip() if raw_val not in (None, '') else ''
        if not val_str:
            if required and ctx.state:
                ctx.state.add_error(
                    f"{self.code}: לא נבחר ערך ב-{par_name} עבור '{cust_label}' (דלת מס' {ctx.item_mark})"
                )
            return None

        opt_map = {k.strip().upper(): k.strip() for k, _ in options}
        canonical = opt_map.get(val_str.upper())
        if canonical is None:
            if ctx.state:
                ctx.state.add_error(
                    f"{self.code}: ערך לא חוקי '{val_str}' עבור {par_name} ב-'{cust_label}'"
                )
            return None

        return canonical

    # ------------------------------------------------------------------
    # Unified Effect resolution (by_param + modifiers)
    # ------------------------------------------------------------------

    def _resolve_effects(
            self,
            ctx: MachineContext,
            cmf: Any,
            gc: Any,
            family_code: str = '',
            require_param: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        """
        Evaluates by_param (default order=10) and modifiers (default order=50) from the
        merged config. Returns (ordered_effects, has_dynamic_param).
        """
        cfg = self._get_config(cmf, family_code=family_code)
        collected: list[tuple[int, int, dict[str, Any]]] = []
        seq = 0
        has_dynamic = False

        # 1. by_param
        by_param = cfg.get('by_param')
        if isinstance(by_param, dict) and by_param:
            has_dynamic = True
            for par_name, mapping in by_param.items():
                val_str = self._get_dropdown_param_value(
                    ctx, cmf, gc, par_name, required=require_param,
                )
                if not val_str:
                    continue
                if mapping == 'raw':
                    collected.append((10, seq, {'value': val_str}))
                    seq += 1
                elif isinstance(mapping, dict):
                    found, matched = self._match_dict_key(mapping, val_str)
                    if found and isinstance(matched, dict):
                        order = int(matched['order']) if matched.get('order') is not None else 10
                        collected.append((order, seq, matched))
                        seq += 1

        # 2. modifiers
        mods = cfg.get('modifiers')
        if isinstance(mods, dict) and mods:
            conditions = self._collect_door_conditions(ctx)
            for cond in conditions:
                found, matched = self._match_dict_key(mods, cond)
                if not found:
                    continue
                if isinstance(matched, dict):
                    order = int(matched['order']) if matched.get('order') is not None else 50
                    collected.append((order, seq, matched))
                    seq += 1
                elif isinstance(matched, str) and matched.strip():
                    collected.append((50, seq, {'label': matched.strip()}))
                    seq += 1

        collected.sort(key=lambda item: (item[0], item[1]))
        return [eff for _, _, eff in collected], has_dynamic

    # ------------------------------------------------------------------
    # Target modifiers (lock / hinge)
    # ------------------------------------------------------------------

    def _collect_target_modifiers(
            self,
            target: str,
            ctx: MachineContext,
            customizer_entries: list[tuple[Any, Any]],
            family_code: str = '',
    ) -> tuple[list[str], list[str]]:
        """
        Collects ordered (macro_suffixes, label_suffixes) for 'lock' or 'hinge' from:
          - the target macro itself (by_param + modifiers)
          - any active customizer with target == target (static suffix/label + by_param + modifiers)
        """
        target_macro = ctx.macros.get(target)
        entries_to_scan = list(customizer_entries)
        if target_macro and all(cmf.id != target_macro.id for cmf, _ in entries_to_scan):
            entries_to_scan.insert(0, (target_macro, None))

        collected: list[tuple[int, int, str, str]] = []
        seq = 0

        for cmf, gc in entries_to_scan:
            if not self._is_macro_enabled(cmf, family_code=family_code):
                continue

            is_own_macro = bool(target_macro and cmf.id == target_macro.id)
            is_targeting = self._get_target(cmf, family_code=family_code) == target
            if not is_own_macro and not is_targeting:
                continue

            cfg = self._get_config(cmf, family_code=family_code)

            # Static suffix/label on external targeting customizer (e.g. target: "lock")
            if is_targeting and not is_own_macro:
                static_sfx = str(cfg.get('suffix') or '').strip()
                static_lbl = str(cfg.get('label') or '').strip()
                if static_sfx or static_lbl:
                    order = int(cfg['order']) if cfg.get('order') is not None else 50
                    collected.append((order, seq, static_sfx, static_lbl))
                    seq += 1

            effects, _ = self._resolve_effects(ctx, cmf, gc, family_code=family_code, require_param=False)
            for eff in effects:
                sfx = str(eff.get('suffix') or '').strip()
                lbl = str(eff.get('label') or '').strip()
                if sfx or lbl:
                    order = int(eff['order']) if eff.get('order') is not None else 50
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

    def resolve_lock_macro_name(
            self,
            ctx: MachineContext,
            customizer_entries: list[tuple[Any, Any]],
            family_code: str = '',
    ) -> str:
        lock_macro = ctx.macros.get('lock')
        base_name = self._get_macro_name(lock_macro, family_code=family_code) if lock_macro else ''
        if not base_name:
            return ''
        suffixes, _ = self._collect_target_modifiers('lock', ctx, customizer_entries, family_code=family_code)
        return base_name + ''.join(suffixes)

    def resolve_hinge_macro_name(
            self,
            ctx: MachineContext,
            customizer_entries: list[tuple[Any, Any]],
            family_code: str = '',
    ) -> str:
        hinge_macro = ctx.macros.get('hinge')
        base_name = self._get_macro_name(hinge_macro, family_code=family_code) if hinge_macro else ''
        if not base_name:
            return ''
        suffixes, _ = self._collect_target_modifiers('hinge', ctx, customizer_entries, family_code=family_code)
        return base_name + ''.join(suffixes)

    def resolve_lock_label_suffixes(
            self,
            ctx: MachineContext,
            customizer_entries: list[tuple[Any, Any]] | None = None,
            family_code: str = '',
    ) -> list[str]:
        if not ctx.macros.get('lock'):
            return []
        entries = (
            customizer_entries
            if customizer_entries is not None
            else self._collect_customizer_entries(ctx)
        )
        _, label_suffixes = self._collect_target_modifiers('lock', ctx, entries, family_code=family_code)
        return label_suffixes

    # ------------------------------------------------------------------
    # Auxiliary customizer resolution (target == 'self')
    # ------------------------------------------------------------------

    def resolve_customizer_macro_name(
            self,
            ctx: MachineContext,
            cmf: Any,
            gc: Any,
            family_code: str = '',
    ) -> str:
        """Builds the final macro name for Essepigi (and similar slot-based machines)."""
        if not self._is_macro_enabled(cmf, family_code=family_code):
            return ''
        if self._get_target(cmf, family_code=family_code) != 'self':
            return ''

        cfg = self._get_config(cmf, family_code=family_code)
        effects, has_dynamic = self._resolve_effects(ctx, cmf, gc, family_code=family_code, require_param=True)

        # Effect 'name' overrides the base template completely.
        override_names = [str(e['name']).strip() for e in effects if e.get('name')]
        template = override_names[-1] if override_names else self._get_macro_name(cmf, family_code=family_code)

        dyn_values = [str(e['value']).strip() for e in effects if e.get('value') not in (None, '')]
        dyn_val = ''.join(dyn_values)
        static_val = str(cfg.get('value') or '').strip()
        effective_val = dyn_val or static_val

        if not template:
            return ''

        result = template
        tokens = _PLACEHOLDER_RE.findall(template)
        if tokens:
            replacements: dict[str, str] = {}
            if 'value' in tokens:
                if not effective_val:
                    return ''
                replacements['value'] = effective_val
            for token in tokens:
                if token == 'value' or token in replacements:
                    continue
                val_str = self._get_dropdown_param_value(ctx, cmf, gc, token, required=True)
                if val_str is None:
                    return ''
                replacements[token] = val_str
            result = _PLACEHOLDER_RE.sub(lambda m: replacements[m.group(1)], template)
        elif has_dynamic and not override_names:
            if not dyn_val:
                return ''
            result = f'{template}{dyn_val}'
        elif static_val and not override_names:
            result = f'{template}{static_val}'

        # Append static + effect suffixes.
        suffixes: list[str] = []
        if cfg.get('suffix'):
            suffixes.append(str(cfg['suffix']).strip())
        for eff in effects:
            if eff.get('suffix'):
                sfx = str(eff['suffix']).strip()
                if sfx not in suffixes:
                    suffixes.append(sfx)
        if suffixes:
            result += ''.join(suffixes)

        return result

    def resolve_customizer_kv(
            self,
            ctx: MachineContext,
            cmf: Any,
            gc: Any,
            family_code: str = '',
    ) -> tuple[str, str] | None:
        """Builds a (key, value) pair for Accord QR payloads."""
        if not self._is_macro_enabled(cmf, family_code=family_code):
            return None
        if self._get_target(cmf, family_code=family_code) != 'self':
            return None

        cfg = self._get_config(cmf, family_code=family_code)
        effects, has_dynamic = self._resolve_effects(ctx, cmf, gc, family_code=family_code, require_param=True)

        override_names = [str(e['name']).strip() for e in effects if e.get('name')]
        key = override_names[-1] if override_names else self._get_macro_name(cmf, family_code=family_code)
        if not key:
            return None

        if any(ch.isspace() or ch == '=' for ch in key):
            if ctx.state:
                ctx.state.add_error(f"{self.code}: שם פרמטר לא תקין '{key}' (רווחים ו-'=' אסורים)")
            return None

        dyn_values = [str(e['value']).strip() for e in effects if e.get('value') not in (None, '')]
        if dyn_values:
            val_str = ''.join(dyn_values)
        elif has_dynamic and not override_names:
            return None
        else:
            static_val = cfg.get('value')
            val_str = str(static_val).strip() if static_val not in (None, '') else '1'

        if any(ch.isspace() for ch in val_str):
            if ctx.state:
                ctx.state.add_error(f"{self.code}: הערך '{val_str}' עבור '{key}' מכיל רווחים")
            return None

        return key, val_str

    def resolve_customizer_label(
            self,
            ctx: MachineContext,
            cmf: Any,
            gc: Any,
            family_code: str = '',
    ) -> str | None:
        """
        Resolves customizer label text for DoorLabel.addons_summary:
          1. label_override in active effect -> exact string
          2. label in active effects -> "<base_label> <effect labels>"
          3. None -> caller uses default format
        """
        cfg = self._get_config(cmf, family_code=family_code)
        effects, _ = self._resolve_effects(ctx, cmf, gc, family_code=family_code, require_param=False)

        overrides = [str(e['label_override']).strip() for e in effects if e.get('label_override')]
        if overrides:
            return overrides[-1]

        effect_labels: list[str] = []
        for eff in effects:
            lbl = str(eff.get('label') or '').strip()
            if lbl and lbl not in effect_labels:
                effect_labels.append(lbl)

        if not effect_labels:
            return None

        cust = getattr(cmf, 'customizer', None)
        base_label = (
                str(cfg.get('label') or '').strip()
                or str(getattr(cmf, 'label_name', '') or '').strip()
                or str(getattr(cust, 'name', '') or '').strip()
        )
        suffix_text = ' '.join(effect_labels)
        return f'{base_label} {suffix_text}'.strip() if base_label else suffix_text


class MachineRegistry:
    """Central registry of all registered CNC machine drivers with auto-discovery."""

    _drivers: ClassVar[dict[str, BaseMachineDriver]] = {}

    @classmethod
    def ensure_discovered(cls) -> None:
        autodiscover_package('apps.production.cnc')

    @classmethod
    def register(cls, code: str, label: str, driver_cls: type[TDriver]) -> type[TDriver]:
        normalized_code = code.strip().upper()
        if not normalized_code:
            raise ValueError('CNC machine driver code cannot be empty.')

        driver_cls.code = normalized_code
        driver_cls.label = label
        cls._drivers[normalized_code] = driver_cls()
        return driver_cls

    @classmethod
    def get(cls, code: str | None, fallback: str = 'ACCORD_STD') -> BaseMachineDriver:
        cls.ensure_discovered()
        key = (code or '').strip().upper()
        if key in cls._drivers:
            return cls._drivers[key]
        if fallback in cls._drivers:
            return cls._drivers[fallback]
        raise KeyError(f"CNC driver '{code}' is not registered and fallback '{fallback}' is unavailable.")

    @classmethod
    def get_or_none(cls, code: str | None) -> BaseMachineDriver | None:
        cls.ensure_discovered()
        key = (code or '').strip().upper()
        return cls._drivers.get(key)

    @classmethod
    def all_drivers(cls) -> list[BaseMachineDriver]:
        cls.ensure_discovered()
        return list(cls._drivers.values())

    @classmethod
    def choices(cls, include_empty: bool = True, empty_label: str = 'ללא שיוך למכונה') -> list[tuple[str, str]]:
        cls.ensure_discovered()
        items = [(drv.code, drv.label) for drv in cls._drivers.values()]
        if include_empty:
            return [('', empty_label)] + items
        return items

    @classmethod
    def library_drivers(cls) -> list[BaseMachineDriver]:
        cls.ensure_discovered()
        return [drv for drv in cls._drivers.values() if drv.supports_library]

    @classmethod
    def library_choices(cls) -> list[tuple[str, str]]:
        return [(drv.code, drv.label) for drv in cls.library_drivers()]


def register_machine(code: str, label: str) -> Callable[[type[TDriver]], type[TDriver]]:
    def _decorator(driver_cls: type[TDriver]) -> type[TDriver]:
        return MachineRegistry.register(code=code, label=label, driver_cls=driver_cls)

    return _decorator

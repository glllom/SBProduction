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

    # Full access to order data and reference caches without modifying core.
    spec: Any = None  # ProductionSpec
    draft: dict[str, Any] = field(default_factory=dict)  # DoorLabel fields
    macros: dict[str, Any] = field(
        default_factory=dict)  # Resolved macros/hardware: lock, hinge, handle, front, perimeter
    state: Any = None  # ItemRuntimeState
    cache: Any = None  # OrderReferenceCache (0 SQL queries, access to Hardware.properties, CustomizerProductionData, etc.)


class BaseMachineDriver(ABC):
    """
    Base interface for a CNC machine driver.

    Each driver must implement build_qr_payload() for BarTender labels and may
    optionally override generate_files() and build_library().
    """

    code: ClassVar[str] = ''
    label: ClassVar[str] = ''
    supports_library: ClassVar[bool] = False

    @abstractmethod
    def build_qr_payload(self, ctx: MachineContext) -> str:
        """Builds the QR payload string for a specific label operation (0, 1, or 2)."""
        raise NotImplementedError

    def generate_files(self, order: Any, specs: list[Any]) -> dict[str, bytes]:
        """Optional CNC control file generator returning {relative_path: content_bytes}."""
        _ = (order, specs)
        return {}

    def build_library(self, scope: LibraryBuildScope) -> Iterator[tuple[str, bytes]]:
        """Optional streaming generator yielding (relative_path, content_bytes) for machine libraries."""
        raise NotImplementedError(
            f"CNC driver '{self.code}' does not implement library generation (build_library)."
        )

    def _get_param(self, obj: Any, key: str, family_code: str = '', default: Any = None) -> Any:
        """Reads a parameter from obj.params via MachineParamsMixin (overridden in Accord)."""
        if not obj or not hasattr(obj, 'get_param'):
            return default
        return obj.get_param(self.code, key, family_code=family_code, default=default)

    def _get_macro_name(self, obj: Any, family_code: str = '') -> str:
        """Returns the macro name/code from JSON key 'name', falling back to obj.file_name."""
        if not obj:
            return ''
        val = self._get_param(obj, 'name', family_code=family_code)
        if val is None or val == '':
            val = getattr(obj, 'file_name', '') or ''
        return str(val).strip()

    def _is_macro_enabled(self, obj: Any, family_code: str = '') -> bool:
        """Checks whether a macro is enabled for this machine (disabled via {'enabled': false})."""
        return self._get_param(obj, 'enabled', family_code=family_code, default=True) is not False

    @staticmethod
    def _is_hardware_role_macro(cmf: Any, ctx: MachineContext) -> bool:
        """Returns True if this macro drives the lock or hinge slot rather than an auxiliary machining op."""
        lock_macro = ctx.macros.get('lock')
        hinge_macro = ctx.macros.get('hinge')
        if (lock_macro and cmf.id == lock_macro.id) or (hinge_macro and cmf.id == hinge_macro.id):
            return True
        cust = getattr(cmf, 'customizer', None)
        hw = getattr(cust, 'hardware', None) if cust else None
        return bool(hw and getattr(hw, 'role', None) in ('LOCK', 'HINGE'))

    @staticmethod
    def _collect_customizer_entries(ctx: MachineContext) -> list[tuple[Any, Any]]:
        """
        Returns pairs of (CustomizerProductionData, OrderItemsGroupCustomizer | None).
        Group customizers come first to preserve their par1..par5 values when also required by the model.
        """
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
    def _match_dict_key(mapping: dict[str, Any], value: str) -> tuple[bool, Any]:
        """Finds a key in mapping using exact match first, then case-insensitive fallback."""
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

    def _collect_lock_modifiers(
            self,
            ctx: MachineContext,
            customizer_entries: list[tuple[Any, Any]],
            family_code: str = '',
    ) -> tuple[list[str], list[str]]:
        """
        Collects ordered lock modifiers (macro_suffixes, label_suffixes) from:
          1. lock_macro.params['lock_suffix_by_handle'] matched against handle physical traits (order=5)
          2. customizer lock_suffix_by_param (order=10)
          3. customizer lock_suffix (order=50)
        """
        collected: list[tuple[int, int, str, str]] = []  # (order, seq, macro_suffix, label_suffix)
        seq = 0

        def _append_modifier(raw_cfg: Any, default_order: int, fallback_label: str = '') -> None:
            nonlocal seq
            if isinstance(raw_cfg, dict):
                sfx = str(raw_cfg.get('suffix') or '').strip()
                lbl = str(
                    raw_cfg.get('label')
                    or raw_cfg.get('label_suffix')
                    or raw_cfg.get('verbose_name')
                    or fallback_label
                    or ''
                ).strip()
                raw_order = raw_cfg.get('order')
                order = int(raw_order) if raw_order is not None else default_order
            elif raw_cfg not in (None, ''):
                sfx = str(raw_cfg).strip()
                lbl = str(fallback_label or '').strip()
                order = default_order
            elif fallback_label:
                sfx = ''
                lbl = str(fallback_label).strip()
                order = default_order
            else:
                return

            if sfx or lbl:
                collected.append((order, seq, sfx, lbl))
                seq += 1

        # 1. Handle physical traits matched against lock_macro.params['lock_suffix_by_handle'].
        lock_macro = ctx.macros.get('lock')
        handle_hw = ctx.macros.get('handle')
        if lock_macro and handle_hw and self._is_macro_enabled(lock_macro, family_code=family_code):
            by_handle = self._get_param(lock_macro, 'lock_suffix_by_handle', family_code=family_code)
            if isinstance(by_handle, dict):
                traits = handle_hw.get_traits() if hasattr(handle_hw, 'get_traits') else []
                for trait in traits:
                    found, matched = self._match_dict_key(by_handle, trait)
                    if found:
                        _append_modifier(matched, default_order=5)

        # 2. Modifiers from active customizers (plus BOM lock_macro if not already in entries).
        entries_to_scan = list(customizer_entries)
        if lock_macro and all(cmf.id != lock_macro.id for cmf, _ in entries_to_scan):
            entries_to_scan.insert(0, (lock_macro, None))

        for cmf, gc in entries_to_scan:
            if not self._is_macro_enabled(cmf, family_code=family_code):
                continue

            default_order = self._get_param(cmf, 'lock_suffix_order', family_code=family_code)

            by_param = self._get_param(cmf, 'lock_suffix_by_param', family_code=family_code)
            if isinstance(by_param, dict):
                param_base_order = int(default_order) if default_order is not None else 10
                for par_name, options_map in by_param.items():
                    if not isinstance(options_map, dict):
                        continue
                    val_str = self._get_dropdown_param_value(ctx, cmf, gc, par_name, required=False)
                    if not val_str:
                        continue
                    found, matched = self._match_dict_key(options_map, val_str)
                    if found:
                        _append_modifier(matched, param_base_order)

            raw_suffix = self._get_param(cmf, 'lock_suffix', family_code=family_code)
            raw_label = self._get_param(cmf, 'lock_label_suffix', family_code=family_code, default='')
            _append_modifier(
                raw_suffix,
                int(default_order) if default_order is not None else 50,
                fallback_label=raw_label,
            )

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
        """Builds the final lock macro name: base name + ordered suffixes."""
        lock_macro = ctx.macros.get('lock')
        base_name = self._get_macro_name(lock_macro, family_code=family_code) if lock_macro else ''
        if not base_name:
            return ''

        macro_suffixes, _ = self._collect_lock_modifiers(ctx, customizer_entries, family_code=family_code)
        return base_name + ''.join(macro_suffixes)

    def resolve_lock_label_suffixes(
            self,
            ctx: MachineContext,
            customizer_entries: list[tuple[Any, Any]] | None = None,
            family_code: str = '',
    ) -> list[str]:
        """Returns the ordered list of text additions appended to lock_name on the printed label."""
        if not ctx.macros.get('lock'):
            return []
        entries = (
            customizer_entries
            if customizer_entries is not None
            else self._collect_customizer_entries(ctx)
        )
        _, label_suffixes = self._collect_lock_modifiers(ctx, entries, family_code=family_code)
        return label_suffixes

    def resolve_customizer_value(
            self,
            ctx: MachineContext,
            cmf: Any,
            gc: Any,
            family_code: str = '',
    ) -> tuple[str | None, bool]:
        """
        Computes a customizer value from JSON params:
          1. param_map: {'par1': {'200': '1'}, ...} -> concatenated code (e.g. '1122')
          2. value_params: 'par1' or ['par1', 'par2'] -> direct dropdown key substitution (e.g. '25')
          3. value: explicit static value in JSON
        Returns (value_or_None, is_dynamic).
        """
        cust = getattr(cmf, 'customizer', None)
        cust_label = getattr(cust, 'name', None) or getattr(cmf, 'file_name', '') or str(cmf)

        # 1. Mapped parameters concatenated into one code.
        param_map = self._get_param(cmf, 'param_map', family_code=family_code)
        if isinstance(param_map, dict) and param_map:
            chunks: list[str] = []
            for par_name, mapping in param_map.items():
                val_str = self._get_dropdown_param_value(ctx, cmf, gc, par_name, required=True)
                if val_str is None:
                    return None, True

                if mapping in ('raw', True) or (isinstance(mapping, dict) and not mapping):
                    chunks.append(val_str)
                elif isinstance(mapping, dict):
                    found, mapped = self._match_dict_key(mapping, val_str)
                    if not found or mapped in (None, ''):
                        if ctx.state:
                            ctx.state.add_error(
                                f"{self.code}: חסר קוד CNC עבור {par_name}='{val_str}' ב-'{cust_label}'"
                            )
                        return None, True
                    chunks.append(str(mapped).strip())
                else:
                    if ctx.state:
                        ctx.state.add_error(
                            f"{self.code}: הגדרה לא תקינה ב-param_map.{par_name} עבור '{cust_label}'"
                        )
                    return None, True

            return ''.join(chunks), True

        # 2. Direct dropdown parameter values (e.g. tris -> 25).
        value_params = self._get_param(cmf, 'value_params', family_code=family_code)
        if value_params:
            params_list = [value_params] if isinstance(value_params, str) else list(value_params)
            chunks = []
            for par_name in params_list:
                val_str = self._get_dropdown_param_value(ctx, cmf, gc, par_name, required=True)
                if val_str is None:
                    return None, True
                chunks.append(val_str)
            return ''.join(chunks), True

        # 3. Static JSON value.
        static_val = self._get_param(cmf, 'value', family_code=family_code)
        if static_val not in (None, ''):
            return str(static_val).strip(), False

        return None, False

    def resolve_customizer_macro_name(
            self,
            ctx: MachineContext,
            cmf: Any,
            gc: Any,
            family_code: str = '',
    ) -> str:
        """
        Builds the final customizer macro name (for Essepigi and similar machines):
          - supports {par1}..{par5} and {value} placeholders in the macro template;
          - appends dynamic param_map / value_params value when no placeholders are present.
        """
        if not self._is_macro_enabled(cmf, family_code=family_code):
            return ''

        template = self._get_macro_name(cmf, family_code=family_code)
        if not template:
            return ''

        result = template
        tokens = _PLACEHOLDER_RE.findall(template)
        if tokens:
            replacements: dict[str, str] = {}
            if 'value' in tokens:
                dyn_val, _ = self.resolve_customizer_value(ctx, cmf, gc, family_code=family_code)
                if not dyn_val:
                    return ''
                replacements['value'] = dyn_val

            for token in tokens:
                if token == 'value' or token in replacements:
                    continue
                val_str = self._get_dropdown_param_value(ctx, cmf, gc, token, required=True)
                if val_str is None:
                    return ''
                replacements[token] = val_str

            result = _PLACEHOLDER_RE.sub(lambda m: replacements[m.group(1)], template)
        else:
            dyn_val, has_dynamic = self.resolve_customizer_value(ctx, cmf, gc, family_code=family_code)
            if has_dynamic:
                if not dyn_val:
                    return ''
                result = f'{template}{dyn_val}'

        if result and ctx.state and hasattr(cmf, 'resolve_modifiers'):
            conditions = ctx.state.get_active_conditions()
            if conditions:
                macro_suffixes, _ = cmf.resolve_modifiers(
                    conditions,
                    machine=self.code,
                    family_code=family_code,
                )
                if macro_suffixes:
                    result += ''.join(macro_suffixes)

        return result


class MachineRegistry:
    """Central registry of all registered CNC machine drivers with auto-discovery."""

    _drivers: ClassVar[dict[str, BaseMachineDriver]] = {}

    @classmethod
    def ensure_discovered(cls) -> None:
        """Ensures all driver modules inside apps.production.cnc are imported."""
        autodiscover_package('apps.production.cnc')

    @classmethod
    def register(cls, code: str, label: str, driver_cls: type[TDriver]) -> type[TDriver]:
        """Registers a CNC driver class under a unique normalized code."""
        normalized_code = code.strip().upper()
        if not normalized_code:
            raise ValueError('CNC machine driver code cannot be empty.')

        driver_cls.code = normalized_code
        driver_cls.label = label
        cls._drivers[normalized_code] = driver_cls()
        return driver_cls

    @classmethod
    def get(cls, code: str | None, fallback: str = 'ACCORD_STD') -> BaseMachineDriver:
        """Returns the registered driver by code, falling back safely if missing."""
        cls.ensure_discovered()
        key = (code or '').strip().upper()
        if key in cls._drivers:
            return cls._drivers[key]
        if fallback in cls._drivers:
            return cls._drivers[fallback]
        raise KeyError(f"CNC driver '{code}' is not registered and fallback '{fallback}' is unavailable.")

    @classmethod
    def get_or_none(cls, code: str | None) -> BaseMachineDriver | None:
        """Returns the driver by code or None if not registered."""
        cls.ensure_discovered()
        key = (code or '').strip().upper()
        return cls._drivers.get(key)

    @classmethod
    def all_drivers(cls) -> list[BaseMachineDriver]:
        """Returns all registered drivers in registration order."""
        cls.ensure_discovered()
        return list(cls._drivers.values())

    @classmethod
    def choices(cls, include_empty: bool = True, empty_label: str = 'ללא שיוך למכונה') -> list[tuple[str, str]]:
        """Returns (code, label) tuples for admin dropdowns without requiring migrations."""
        cls.ensure_discovered()
        items = [(drv.code, drv.label) for drv in cls._drivers.values()]
        if include_empty:
            return [('', empty_label)] + items
        return items

    @classmethod
    def library_drivers(cls) -> list[BaseMachineDriver]:
        """Returns only drivers that support macro library generation."""
        cls.ensure_discovered()
        return [drv for drv in cls._drivers.values() if drv.supports_library]

    @classmethod
    def library_choices(cls) -> list[tuple[str, str]]:
        """Returns (code, label) tuples for the CNC library builder UI."""
        return [(drv.code, drv.label) for drv in cls.library_drivers()]


def register_machine(code: str, label: str) -> Callable[[type[TDriver]], type[TDriver]]:
    """Decorator registering a BaseMachineDriver subclass in MachineRegistry."""

    def _decorator(driver_cls: type[TDriver]) -> type[TDriver]:
        return MachineRegistry.register(code=code, label=label, driver_cls=driver_cls)

    return _decorator

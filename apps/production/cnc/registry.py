"""
Реестр и базовый контракт драйверов станков ЧПУ (apps.production.cnc.registry).

Назначение модуля:
    Отвязывает генерацию наклеек (DoorLabelGenerator) и экспорт файлов ЧПУ от
    конкретных моделей станков. Все правила синтаксиса QR-кодов и генерации файлов
    вынесены в отдельные независимые драйверы внутри пакета apps/production/cnc/.

Как добавить новый станок ЧПУ (например, Biesse или Homag):
    1. Создайте файл apps/production/cnc/biesse.py.
    2. Унаследуйте класс от BaseMachineDriver и повесьте декоратор:
           @register_machine("BIESSE", label="Biesse Rover")
           class BiesseDriver(BaseMachineDriver):
               def build_qr_payload(self, ctx: MachineContext) -> str:
                   ...
    3. Перезапустите сервер и выберите "Biesse Rover" у нужной станции в админке.
    Никакие файлы ядра редактировать не нужно.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Type, Iterator

from django.core.exceptions import ObjectDoesNotExist

_PLACEHOLDER_RE = re.compile(r'\{(par[1-5]|value)\}')
_PAR_NAME_RE = re.compile(r'^par([1-5])$')

if TYPE_CHECKING:
    from apps.production.library import LibraryBuildScope

from apps.production.registry_utils import autodiscover_package


@dataclass(frozen=True)
class MachineContext:
    order_number: str
    item_mark: str
    label_type: int
    leaf_role: int

    width_mm: float
    height_mm: float
    thickness_mm: float
    width_bottom_mm: Optional[float] = None

    edge_type: str = 'STANDARD'
    rebate: bool = False
    cnc_program: str = ''

    lock_height: Optional[float] = None
    hinge_heights: List[float] = field(default_factory=list)
    engraving_data: Dict[str, Any] = field(default_factory=dict)

    # Универсальный доступ ко всем данным заказа и справочникам без правки ядра
    spec: Any = None  # ProductionSpec
    draft: Dict[str, Any] = field(
        default_factory=dict)  # все поля DoorLabel (completion_date, direction, is_paint, front_program_code...)
    macros: Dict[str, Any] = field(default_factory=dict)  # подобранные объекты макросов: lock, hinge, front
    state: Any = None  # ItemRuntimeState (order, group, item, product, customizers)
    cache: Any = None  # OrderReferenceCache (0 SQL-запросов, доступ к Hardware.par1..3, CustomizerMacroFile и т.д.)


class BaseMachineDriver(ABC):
    """
    Базовый интерфейс драйвера станка ЧПУ.

    Каждый станок обязан реализовать build_qr_payload() для печати наклеек BarTender
    и при необходимости может переопределить generate_files() для выгрузки файлов
    (XML, PGMX, MPR и др.) на сервер или в ZIP-архив.
    """

    code: str = ''
    label: str = ''
    # Включите True в подклассе, если драйвер реализует build_library()
    supports_library: bool = False

    @abstractmethod
    def build_qr_payload(self, ctx: MachineContext) -> str:
        """
        Формирует строку QR-кода для конкретной операции (наклейки 0, 1 или 2).

        Args:
            ctx: MachineContext с габаритами в мм, программами и высотами фурнитуры.

        Returns:
            Готовая строка для записи в DoorLabel.qr_payload.
        """
        raise NotImplementedError

    def generate_files(self, order, specs: List[Any]) -> Dict[str, bytes]:
        """
        Опциональный генератор управляющих файлов ЧПУ для заказа.

        Args:
            order: Объект заказа (apps.orders.models.Order).
            specs: Список ProductionSpec позиций, попавших в выгрузку.

        Returns:
            Словарь {относительный_путь_файла: содержимое_в_байтах},
            например {'doors/door_1/hinges.xml': b'<?xml ...>'}.
            По умолчанию пустой словарь (станок работает только по QR-кодам).
        """
        return {}

    def build_library(self, scope: LibraryBuildScope) -> Iterator[Tuple[str, bytes]]:
        """
        Опциональный потоковый генератор библиотеки макросов / исполняемых файлов станка.

        Использует yield (относительный_путь, байты), чтобы пересборка тысяч файлов
        не требовала хранения всей библиотеки в оперативной памяти.

        Пример:
            yield "DoorModel/LockA/HingeB/Front01.pgmx", rendered_text.encode('utf-8')
        """
        raise NotImplementedError(
            f"Драйвер '{self.code}' не реализует генерацию библиотеки (build_library)."
        )

    def _get_param(self, obj, key: str, family_code: str = '', default=None):
        """Читает параметр из obj.params через MachineParamsMixin (переопределяется в Accord)."""
        if not obj or not hasattr(obj, 'get_param'):
            return default
        return obj.get_param(self.code, key, family_code=family_code, default=default)

    def _get_macro_name(self, obj, family_code: str = '') -> str:
        """Возвращает имя/код макроса по ключу 'name' с откатом на obj.file_name."""
        if not obj:
            return ''
        val = self._get_param(obj, 'name', family_code=family_code)
        if val is None or val == '':
            val = getattr(obj, 'file_name', '') or ''
        return str(val).strip()

    def _is_macro_enabled(self, obj, family_code: str = '') -> bool:
        """Позволяет явно отключить кастомизатор для конкретного станка через {"enabled": false}."""
        return self._get_param(obj, 'enabled', family_code=family_code, default=True) is not False

    @staticmethod
    def _collect_customizer_entries(ctx: MachineContext) -> List[Tuple[Any, Any]]:
        """
        Возвращает список пар (CustomizerMacroFile, GroupCustomizer | None).
        Групповые кастомизаторы идут первыми, чтобы сохранить их par1..par5,
        если тот же кастомизатор указан и в обязательных для модели.
        """
        state = ctx.state
        if not state:
            return []

        cached_map = getattr(ctx.cache, 'customizer_macros', None) if ctx.cache else None
        pairs: List[Tuple[Any, Any]] = []
        seen_ids: set[int] = set()

        def _get_cmf(cust):
            if isinstance(cached_map, dict):
                return cached_map.get(cust.id)
            try:
                return cust.macro_file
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
    def _match_dict_key(mapping: Dict[str, Any], value: str) -> Tuple[bool, Any]:
        """Ищет ключ в словаре (сначала точное совпадение, затем без учёта регистра)."""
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
            cmf,
            gc,
            par_name: str,
            required: bool = True,
    ) -> Optional[str]:
        """
        Читает значение par1..par5 и гарантирует, что параметр задан через закрытый
        список опций (parN_options), а не свободный текст.
        """
        m = _PAR_NAME_RE.match(str(par_name or '').strip())
        if not m:
            if ctx.state:
                ctx.state.add_error(f"{self.code}: некорректное имя параметра '{par_name}'")
            return None

        par_num = int(m.group(1))
        cust = getattr(cmf, 'customizer', None) or (getattr(gc, 'customizer', None) if gc else None)
        cust_label = getattr(cust, 'name', None) or getattr(cmf, 'file_name', '') or str(cmf)

        options = cust.get_parameter_options(par_num) if cust else []
        if not options:
            if ctx.state:
                ctx.state.add_error(
                    f"{self.code}: параметр {par_name} в '{cust_label}' не имеет списка выбора"
                )
            return None

        raw_val = getattr(gc, par_name, None) if gc is not None else None
        if raw_val in (None, '') and cust is not None:
            raw_val = getattr(cust, f'{par_name}_value', None)

        val_str = str(raw_val).strip() if raw_val not in (None, '') else ''
        if not val_str:
            if required and ctx.state:
                ctx.state.add_error(
                    f"{self.code}: не выбрано значение {par_name} для '{cust_label}' (дверь {ctx.item_mark})"
                )
            return None

        opt_map = {k.strip().upper(): k.strip() for k, _ in options}
        canonical = opt_map.get(val_str.upper())
        if canonical is None:
            if ctx.state:
                ctx.state.add_error(
                    f"{self.code}: недопустимое значение '{val_str}' для {par_name} в '{cust_label}'"
                )
            return None

        return canonical

    def _collect_lock_modifiers(
            self,
            ctx: MachineContext,
            customizer_entries: List[Tuple[Any, Any]],
            family_code: str = '',
    ) -> Tuple[List[str], List[str]]:
        """
        Собирает в едином порядке (order) пары модификаторов замка:
        (macro_suffixes, label_suffixes) от ручки (order=5),
        lock_suffix_by_param (order=10) и lock_suffix (order=50).
        """
        collected: List[Tuple[int, int, str, str]] = []  # (order, seq, macro_suffix, label_suffix)
        seq = 0

        def _append_modifier(raw_cfg, default_order: int, fallback_label: str = '') -> None:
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
                order = int(raw_cfg.get('order', default_order))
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

        # 1. Модификатор от особой ручки (HardwareMacroFile.params)
        handle_macro = ctx.macros.get('handle')
        if handle_macro and self._is_macro_enabled(handle_macro, family_code=family_code):
            h_order = self._get_param(handle_macro, 'lock_suffix_order', family_code=family_code)
            h_suffix = self._get_param(handle_macro, 'lock_suffix', family_code=family_code)
            h_label = self._get_param(handle_macro, 'lock_label_suffix', family_code=family_code, default='')
            _append_modifier(h_suffix, int(h_order) if h_order is not None else 5, fallback_label=h_label)

        # 2. Модификаторы от кастомизаторов и их параметров
        for cmf, gc in customizer_entries:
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
            _append_modifier(raw_suffix, int(default_order) if default_order is not None else 50,
                             fallback_label=raw_label)

        collected.sort(key=lambda item: (item[0], item[1]))

        macro_suffixes: List[str] = []
        label_suffixes: List[str] = []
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
            customizer_entries: List[Tuple[Any, Any]],
            family_code: str = '',
    ) -> str:
        """Собирает итоговое имя макроса замка: база + отсортированные суффиксы."""
        lock_macro = ctx.macros.get('lock')
        base_name = self._get_macro_name(lock_macro, family_code=family_code) if lock_macro else ''
        if not base_name:
            return ''

        macro_suffixes, _ = self._collect_lock_modifiers(ctx, customizer_entries, family_code=family_code)
        return base_name + "".join(macro_suffixes)

    def resolve_lock_label_suffixes(
            self,
            ctx: MachineContext,
            customizer_entries: Optional[List[Tuple[Any, Any]]] = None,
            family_code: str = '',
    ) -> List[str]:
        """Возвращает упорядоченный список текстовых дополнений для надписи замка на наклейке."""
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
            cmf,
            gc,
            family_code: str = '',
    ) -> Tuple[Optional[str], bool]:
        """
        Вычисляет значение параметра кастомизатора из JSON:
          1. param_map: {"par1": {"200": "1"}, "par2": {"100": "1"}, ...} -> склейка "1122"
          2. value_params: "par1" или ["par1", "par2"] -> прямая подстановка ключей списка (напр. "25")
          3. value: явное статическое значение в JSON
        Возвращает (значение_или_None, использовался_ли_динамический_расчёт).
        """
        cust = getattr(cmf, 'customizer', None)
        cust_label = getattr(cust, 'name', None) or getattr(cmf, 'file_name', '') or str(cmf)

        # 1. Маппинг параметров -> склейка в одно значение (например, 1122)
        param_map = self._get_param(cmf, 'param_map', family_code=family_code)
        if isinstance(param_map, dict) and param_map:
            chunks: List[str] = []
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
                                f"{self.code}: нет кода ЧПУ для {par_name}='{val_str}' в '{cust_label}'"
                            )
                        return None, True
                    chunks.append(str(mapped).strip())
                else:
                    if ctx.state:
                        ctx.state.add_error(
                            f"{self.code}: некорректный param_map.{par_name} в '{cust_label}'"
                        )
                    return None, True

            return "".join(chunks), True

        # 2. Прямое чтение одного или нескольких dropdown-параметров (например, tris -> 25)
        value_params = self._get_param(cmf, 'value_params', family_code=family_code)
        if value_params:
            params_list = [value_params] if isinstance(value_params, str) else list(value_params)
            chunks = []
            for par_name in params_list:
                val_str = self._get_dropdown_param_value(ctx, cmf, gc, par_name, required=True)
                if val_str is None:
                    return None, True
                chunks.append(val_str)
            return "".join(chunks), True

        # 3. Статическое значение из JSON (если задано явно)
        static_val = self._get_param(cmf, 'value', family_code=family_code)
        if static_val not in (None, ''):
            return str(static_val).strip(), False

        return None, False

    def resolve_customizer_macro_name(
            self,
            ctx: MachineContext,
            cmf,
            gc,
            family_code: str = '',
    ) -> str:
        """
        Собирает готовое имя макроса кастомизатора (для Essepigi и аналогичных станков):
          - поддерживает плейсхолдеры {par1}..{par5} и {value} в имени;
          - если плейсхолдеров нет, но заданы param_map / value_params -> доклеивает значение в хвост
            (напр. 'tris' + '25' -> 'tris25').
        """
        if not self._is_macro_enabled(cmf, family_code=family_code):
            return ''

        template = self._get_macro_name(cmf, family_code=family_code)
        if not template:
            return ''

        tokens = _PLACEHOLDER_RE.findall(template)
        if tokens:
            replacements: Dict[str, str] = {}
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

            return _PLACEHOLDER_RE.sub(lambda m: replacements[m.group(1)], template)

        dyn_val, has_dynamic = self.resolve_customizer_value(ctx, cmf, gc, family_code=family_code)
        if has_dynamic:
            if not dyn_val:
                return ''
            return f"{template}{dyn_val}"

        return template


class MachineRegistry:
    """
    Центральный реестр всех зарегистрированных драйверов ЧПУ.

    Автоматически подгружает модули пакета apps.production.cnc при первом обращении,
    поэтому работает одинаково надёжно в runserver, management-командах и тестах.
    """

    _drivers: Dict[str, BaseMachineDriver] = {}

    @classmethod
    def ensure_discovered(cls) -> None:
        """Гарантирует, что все файлы внутри apps/production/cnc/ импортированы."""
        autodiscover_package('apps.production.cnc')

    @classmethod
    def register(cls, code: str, label: str, driver_cls: Type[BaseMachineDriver]) -> Type[BaseMachineDriver]:
        """Регистрирует класс драйвера под уникальным строковым кодом станка."""
        normalized_code = code.strip().upper()
        if not normalized_code:
            raise ValueError("Код драйвера станка ЧПУ не может быть пустым.")

        driver_cls.code = normalized_code
        driver_cls.label = label
        cls._drivers[normalized_code] = driver_cls()
        return driver_cls

    @classmethod
    def get(cls, code: Optional[str], fallback: str = 'ACCORD_STD') -> BaseMachineDriver:
        """
        Возвращает экземпляр драйвера по коду станка.
        Если код не найден (например, станок удалили из кода, но он остался в старой записи),
        безопасно возвращает драйвер по умолчанию (ACCORD_STD).
        """
        cls.ensure_discovered()
        key = (code or '').strip().upper()
        if key in cls._drivers:
            return cls._drivers[key]
        if fallback in cls._drivers:
            return cls._drivers[fallback]
        raise KeyError(f"Драйвер ЧПУ '{code}' не зарегистрирован и fallback '{fallback}' недоступен.")

    @classmethod
    def get_or_none(cls, code: Optional[str]) -> Optional[BaseMachineDriver]:
        """Возвращает драйвер по коду или None, если такой станок не зарегистрирован."""
        cls.ensure_discovered()
        key = (code or '').strip().upper()
        return cls._drivers.get(key)

    @classmethod
    def all_drivers(cls) -> List[BaseMachineDriver]:
        """Возвращает список всех зарегистрированных драйверов (в порядке регистрации)."""
        cls.ensure_discovered()
        return list(cls._drivers.values())

    @classmethod
    def choices(cls, include_empty: bool = True, empty_label: str = 'ללא שיוך למכונה') -> List[Tuple[str, str]]:
        """
        Формирует список (code, label) для выпадающих списков в формах админки.
        Позволяет подключать новые станки без создания Django-миграций.
        """
        cls.ensure_discovered()
        items = [(drv.code, drv.label) for drv in cls._drivers.values()]
        if include_empty:
            return [('', empty_label)] + items
        return items

    @classmethod
    def library_drivers(cls) -> List[BaseMachineDriver]:
        """Возвращает только драйверы, поддерживающие генерацию библиотеки макросов."""
        cls.ensure_discovered()
        return [drv for drv in cls._drivers.values() if getattr(drv, 'supports_library', False)]

    @classmethod
    def library_choices(cls) -> List[Tuple[str, str]]:
        """Список (code, label) для выбора станка в конструкторе библиотек."""
        return [(drv.code, drv.label) for drv in cls.library_drivers()]


def register_machine(code: str, label: str):
    """
    Декоратор регистрации драйвера станка ЧПУ.

    Пример:
        @register_machine("ESSEPIGI", label="Essepigi")
        class EssepigiDriver(BaseMachineDriver):
            ...
    """

    def _decorator(driver_cls: Type[BaseMachineDriver]) -> Type[BaseMachineDriver]:
        return MachineRegistry.register(code=code, label=label, driver_cls=driver_cls)

    return _decorator

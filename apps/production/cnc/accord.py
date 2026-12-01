"""
Драйверы станка ЧПУ SCM Accord (apps.production.cnc.accord):
  - ACCORD_STD:    библиотечный режим (путь по семейству, замку и петле)
  - ACCORD_CUSTOM: режим ручного проекта (путь по заказу и номеру группы)

Общий формат QR-кода (разделитель — пробел):
    <путь_к_файлу.pgmx> DX<H_mm> DY<W_mm> DZ<T_mm> lock=<mm|0>
    h1=<mm|0> h2=<mm|0> h3=<mm|0> h4=<mm|0> h5=<mm|0>
    en=<front_code|0> p1=<val|0> p2=<val|0> p3=<val|0> p4=<val|0> p5=<val|0> p6=<val|0>
"""

from __future__ import annotations

from abc import abstractmethod

from django.core.exceptions import ObjectDoesNotExist

from apps.production.models import DoorLabel
from .registry import BaseMachineDriver, MachineContext, register_machine


def _fmt(val, default: str = "0") -> str:
    """Форматирует число без лишних нулей после точки или возвращает default."""
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, (int, float)):
        return f"{val:g}"
    return str(val).strip() or default


def _cm_to_mm_str(val: float | None) -> str:
    """Переводит координату из см в мм (если нет значения — '0')."""
    if val is None:
        return "0"
    return _fmt(round(float(val) * 10.0, 2))


def _ensure_ext(path: str, ext: str = ".pgmx") -> str:
    """Добавляет расширение .pgmx, если его ещё нет в конце пути."""
    return path if path.lower().endswith(ext.lower()) else f"{path}{ext}"


class _BaseAccordDriver(BaseMachineDriver):
    """Общая логика сборки QR-строк для всех режимов SCM Accord."""

    FILE_EXT = ".pgmx"
    PARAM_COUNT = 6  # p1..p6

    def build_qr_payload(self, ctx: MachineContext) -> str:
        family_code = self._resolve_family_code(ctx)
        customizer_entries = self._collect_customizer_entries(ctx)

        # 1. Путь и имя файла (реализуется в подклассе)
        file_path = self._build_file_path(ctx, family_code, customizer_entries)

        # 2. Габариты полотна в мм без доп. вычислений (без '=')
        dimensions = [
            f"DX{_fmt(ctx.height_mm)}",
            f"DY{_fmt(ctx.width_mm)}",
            f"DZ{_fmt(ctx.thickness_mm)}",
        ]

        # 3. Параметры (с '=')
        is_finishing = ctx.label_type == DoorLabel.LabelType.FINISHING
        if is_finishing:
            lock_val = self._resolve_lock_height_mm(ctx)
            hinge_vals = self._resolve_hinge_heights_mm(ctx)
            en_val = self._resolve_engraving_param(ctx, family_code)
            p_vals = self._collect_customizer_params(ctx, customizer_entries, family_code)
        else:
            # Для обгонок (0/1) параметры финишной обработки обнуляем
            lock_val = "0"
            hinge_vals = ["0"] * 5
            en_val = "0"
            p_vals = ["0"] * self.PARAM_COUNT

        parts = [file_path, *dimensions, f"lock={lock_val}"]
        parts.extend(f"h{i + 1}={val}" for i, val in enumerate(hinge_vals))
        parts.append(f"en={en_val}")
        parts.extend(f"p{i + 1}={val}" for i, val in enumerate(p_vals))

        return " ".join(parts)

    @abstractmethod
    def _build_file_path(
            self,
            ctx: MachineContext,
            family_code: str,
            customizer_entries: list,
    ) -> str:
        """Возвращает путь и имя .pgmx файла для конкретного режима Accord."""
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Общие помощники чтения параметров из JSON (с фолбэком ACCORD_CUSTOM -> ACCORD_STD)
    # ------------------------------------------------------------------

    @staticmethod
    def _get_from_machine_section(obj, machine_code: str, key: str, family_code: str = ''):
        """Читает ключ строго внутри секции конкретного станка в obj.params (без отката в корень)."""
        data = getattr(obj, 'params', None)
        if not isinstance(data, dict):
            return None

        target = (machine_code or '').strip().upper()
        machine_cfg = data.get(target)
        if not isinstance(machine_cfg, dict):
            machine_cfg = next(
                (
                    v for k, v in data.items()
                    if isinstance(k, str) and k.strip().upper() == target and isinstance(v, dict)
                ),
                None,
            )
        if not isinstance(machine_cfg, dict):
            return None

        fam_key = (family_code or '').strip()
        if fam_key:
            by_family = machine_cfg.get('by_family')
            if isinstance(by_family, dict):
                fam_cfg = by_family.get(fam_key)
                if isinstance(fam_cfg, dict) and key in fam_cfg and fam_cfg[key] is not None:
                    return fam_cfg[key]

        if key in machine_cfg and machine_cfg[key] is not None:
            return machine_cfg[key]

        return None

    def _get_param(self, obj, key: str, family_code: str = '', default=None):
        """
        Ищет параметр в obj.params:
          1. Секция текущего станка (self.code)
          2. Для ACCORD_CUSTOM — фолбэк в секцию ACCORD_STD (чтобы не дублировать JSON)
          3. Корень JSON -> default
        """
        if not obj:
            return default

        if self.code != 'ACCORD_STD':
            own_val = self._get_from_machine_section(obj, self.code, key, family_code)
            if own_val is not None:
                return own_val
            return obj.get_param('ACCORD_STD', key, family_code=family_code, default=default)

        return obj.get_param(self.code, key, family_code=family_code, default=default)

    def _get_macro_name(self, obj, family_code: str = '') -> str:
        """Возвращает имя/код макроса по ключу 'name' с откатом на obj.file_name."""
        if not obj:
            return ''
        val = self._get_param(obj, 'name', family_code=family_code)
        if val is None or val == '':
            val = getattr(obj, 'file_name', '') or ''
        return str(val).strip()

    # ------------------------------------------------------------------
    # Общие помощники по двери, направлению, створкам и параметрам
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_family_code(ctx: MachineContext) -> str:
        code = str(ctx.draft.get('product_family_code') or '').strip()
        if not code and ctx.state:
            product = getattr(ctx.state, 'product', None)
            family = getattr(product, 'product_family', None) if product else None
            code = str(getattr(family, 'code', '') or '').strip()
        return code or "0"

    @staticmethod
    def _resolve_leaf_suffix(ctx: MachineContext) -> str:
        """Возвращает суффикс створки для двустворчатой двери ('_dbl1' / '_dbl2' / '')."""
        if ctx.leaf_role == DoorLabel.LeafRole.ACTIVE:
            return '_dbl1'
        if ctx.leaf_role == DoorLabel.LeafRole.PASSIVE:
            return '_dbl2'
        return ''

    def _resolve_direction(self, ctx: MachineContext) -> str:
        """Возвращает 'L' или 'R'; для пассивной створки инвертирует сторону."""
        item = getattr(ctx.state, 'item', None) if ctx.state else None
        candidates = (
            getattr(ctx.spec, 'direction_code', ''),
            getattr(ctx.spec, 'direction', ''),
            ctx.draft.get('direction', ''),
            getattr(item, 'direction', ''),
        )

        direction = ''
        for raw in candidates:
            val = str(raw or '').strip().upper()
            if val in ('L', 'LEFT'):
                direction = 'L'
                break
            if val in ('R', 'RIGHT'):
                direction = 'R'
                break

        if not direction:
            if ctx.state:
                ctx.state.add_error(
                    f"{self.label or self.code}: לא הוגדר כיוון פתיחה (L/R) לדלת מס' {ctx.item_mark}"
                )
            return ''

        if ctx.leaf_role == DoorLabel.LeafRole.PASSIVE:
            direction = 'R' if direction == 'L' else 'L'

        return direction

    @staticmethod
    def _resolve_lock_height_mm(ctx: MachineContext) -> str:
        has_lock = ctx.spec is None or bool(getattr(ctx.spec, 'lock_id', None))
        if not has_lock or ctx.lock_height is None:
            return "0"

        lock_mm = round(float(ctx.lock_height) * 10.0, 2)
        if lock_mm < 0 and ctx.height_mm:
            lock_mm = round(float(ctx.height_mm) + lock_mm, 2)
        return _fmt(lock_mm)

    @staticmethod
    def _resolve_hinge_heights_mm(ctx: MachineContext) -> list[str]:
        hinges = [_cm_to_mm_str(h) for h in list(ctx.hinge_heights or [])[:5]]
        while len(hinges) < 5:
            hinges.append("0")
        return hinges

    def _resolve_engraving_param(self, ctx: MachineContext, family_code: str) -> str:
        front_obj = ctx.macros.get('front')
        if hasattr(front_obj, 'get_param'):
            raw = self._get_macro_name(front_obj, family_code=family_code)
        else:
            raw = front_obj or ctx.draft.get('front_program_code') or ''
        return _fmt(raw)

    @staticmethod
    def _collect_customizer_entries(ctx: MachineContext) -> list:
        """Собирает объекты CustomizerMacroFile для обязательных и групповых кастомизаторов."""
        state = ctx.state
        if not state:
            return []

        cached_map = getattr(ctx.cache, 'customizer_macros', None) if ctx.cache else None
        customizers = []
        seen_ids: set[int] = set()

        product = getattr(state, 'product', None)
        if product and ctx.cache:
            req_map = getattr(ctx.cache, 'required_customizers_by_product', None) or {}
            for cust in req_map.get(product.id, []):
                if cust.id not in seen_ids:
                    seen_ids.add(cust.id)
                    customizers.append(cust)

        for gc in getattr(state, 'customizers', None) or []:
            cust = getattr(gc, 'customizer', None)
            if cust and cust.id not in seen_ids:
                seen_ids.add(cust.id)
                customizers.append(cust)

        entries = []
        for cust in customizers:
            cmf = None
            if isinstance(cached_map, dict):
                cmf = cached_map.get(cust.id)
            else:
                try:
                    cmf = cust.macro_file
                except ObjectDoesNotExist:
                    cmf = None

            if cmf is not None:
                entries.append(cmf)

        return entries

    def _collect_customizer_params(
            self,
            ctx: MachineContext,
            customizer_entries: list,
            family_code: str,
    ) -> list[str]:
        """
        Заполняет p1..p6 из params объекта CustomizerMacroFile:
          1. Явные ключи p1..p6:       {"ACCORD_STD": {"p1": 1, "p2": 50}}
          2. Номер слота (1..6) + val: {"ACCORD_STD": {"slot": 3, "value": 1}} (или "name")
          3. Значение без слота:       {"ACCORD_STD": {"name": 12}} -> первый свободный p1..p6
        """
        values = ["0"] * self.PARAM_COUNT
        unassigned: list[str] = []

        for cmf in customizer_entries:
            explicit_found = False
            for idx in range(1, self.PARAM_COUNT + 1):
                raw_p = self._get_param(cmf, f'p{idx}', family_code=family_code)
                if raw_p not in (None, ''):
                    values[idx - 1] = _fmt(raw_p)
                    explicit_found = True
            if explicit_found:
                continue

            raw_slot = self._get_param(cmf, 'slot', family_code=family_code)
            raw_val = self._get_param(cmf, 'value', family_code=family_code)
            if raw_val in (None, ''):
                raw_val = self._get_param(cmf, 'name', family_code=family_code)

            if raw_slot not in (None, ''):
                try:
                    slot = int(raw_slot)
                except (ValueError, TypeError):
                    if ctx.state:
                        ctx.state.add_error(f"{self.code}: некорректный слот '{raw_slot}'")
                    continue

                if 1 <= slot <= self.PARAM_COUNT:
                    values[slot - 1] = _fmt(raw_val, default="1")
                elif ctx.state:
                    ctx.state.add_error(f"{self.code}: недопустимый слот p{slot} (допустимо 1–6)")
                continue

            if raw_val not in (None, ''):
                unassigned.append(_fmt(raw_val))

        for val in unassigned:
            for idx in range(self.PARAM_COUNT):
                if values[idx] == "0":
                    values[idx] = val
                    break

        return values


@register_machine('ACCORD_STD', label='Accord (ספרייה)')
class AccordStandardDriver(_BaseAccordDriver):
    """Библиотечный режим SCM Accord."""

    ROOT_DIR = "\\"
    NO_MACRO_FALLBACK = "0"

    def _build_file_path(
            self,
            ctx: MachineContext,
            family_code: str,
            customizer_entries: list,
    ) -> str:
        root = self.ROOT_DIR.rstrip("\\")

        # Для обгонок (0/1), если задан файл периметральной обработки
        if ctx.label_type in (DoorLabel.LabelType.PRE_ROUGHING, DoorLabel.LabelType.ROUGHING) and ctx.cnc_program:
            prog = _ensure_ext(ctx.cnc_program.strip(), self.FILE_EXT)
            return f"{root}\\{prog}"

        # Макрос замка (+ lock_suffix)
        lock_macro = ctx.macros.get('lock')
        lock_code = self._get_macro_name(lock_macro, family_code=family_code) if lock_macro else ''
        if lock_code:
            for cmf in customizer_entries:
                suffix = self._get_param(cmf, 'lock_suffix', family_code=family_code)
                if suffix not in (None, ''):
                    lock_code += str(suffix).strip()
        lock_dir = lock_code or self.NO_MACRO_FALLBACK

        # Макрос петли
        hinge_macro = ctx.macros.get('hinge')
        hinge_code = self._get_macro_name(hinge_macro, family_code=family_code) if hinge_macro else ''
        hinge_dir = hinge_code or self.NO_MACRO_FALLBACK

        # Суффикс двустворчатой створки и направление
        leaf_suffix = self._resolve_leaf_suffix(ctx)
        direction = self._resolve_direction(ctx) or "0"

        file_name = f"{family_code}_{lock_dir}_{hinge_dir}{leaf_suffix}_{direction}{self.FILE_EXT}"
        return f"{root}\\{family_code}\\{lock_dir}\\{hinge_dir}\\{file_name}"


@register_machine('ACCORD_CUSTOM', label='Accord (פרויקט ידני)')
class AccordCustomDriver(_BaseAccordDriver):
    """Режим ручного проекта SCM Accord (פרט מיוחד) по номеру группы."""

    PROJECTS_ROOT = r"\PROJECTS"

    def _build_file_path(
            self,
            ctx: MachineContext,
            family_code: str,
            customizer_entries: list,
    ) -> str:
        root = self.PROJECTS_ROOT.rstrip("\\")
        group_num = self._resolve_group_number(ctx)
        leaf_suffix = self._resolve_leaf_suffix(ctx)
        direction = self._resolve_direction(ctx)
        dir_suffix = f"_{direction}" if direction else ""
        return f"{root}\\{ctx.order_number}\\g{group_num}{leaf_suffix}{dir_suffix}{self.FILE_EXT}"

    @staticmethod
    def _resolve_group_number(ctx: MachineContext) -> int:
        """Возвращает 1-based порядковый номер группы в заказе (по id, как на странице заказа)."""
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

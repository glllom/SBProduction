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

    FILE_EXT = ".pgm"

    def _collect_customizer_kv_pairs(
            self,
            ctx: MachineContext,
            customizer_entries: list,
            family_code: str,
    ) -> list[tuple[str, str]]:
        """
        Формирует список (key, value) для активных кастомизаторов на Accord:
          - key берётся из ACCORD.name -> root.name -> file_name (если пусто — кастомизатор пропускается);
          - если заданы param_map / value_params -> подставляется вычисленное значение (25, 1122);
          - если параметров нет -> передаётся логическая '1' (напр. gu=1).
        """
        pairs: list[tuple[str, str]] = []
        seen_keys: set[str] = set()

        for cmf, gc in customizer_entries:
            if not self._is_macro_enabled(cmf, family_code=family_code):
                continue

            key = self._get_macro_name(cmf, family_code=family_code)
            if not key:
                continue

            if any(ch.isspace() or ch == '=' for ch in key):
                if ctx.state:
                    ctx.state.add_error(f"{self.code}: שם פרמטר לא תקין '{key}' (רווחים ו-'=' אסורים)")
                continue

            resolved_val, has_dynamic = self.resolve_customizer_value(ctx, cmf, gc, family_code=family_code)
            if has_dynamic:
                if not resolved_val:
                    continue  # ошибка уже добавлена в ctx.state
                val_str = resolved_val
            else:
                val_str = _fmt(resolved_val, default="1") if resolved_val not in (None, '') else "1"

            if any(ch.isspace() for ch in val_str):
                if ctx.state:
                    ctx.state.add_error(f"{self.code}: הערך '{val_str}' עבור '{key}' מכיל רווחים")
                continue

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

        # 1. Путь и имя файла (реализуется в подклассе)
        file_path = self._build_file_path(ctx, family_code, customizer_entries)

        # 2. Габариты полотна в мм
        dimensions = [
            f"DX{_fmt(ctx.height_mm)}",
            f"DY{_fmt(ctx.width_mm)}",
            f"DZ{_fmt(ctx.thickness_mm)}",
        ]
        if (
                ctx.width_bottom_mm is not None
                and ctx.width_bottom_mm > 0
                and round(float(ctx.width_bottom_mm), 2) != round(float(ctx.width_mm or 0), 2)
        ):
            dimensions.append(f"bDY={_fmt(ctx.width_bottom_mm)}")

        # 3. Параметры замка, петель, гравировки и кастомизаторов
        is_finishing = ctx.label_type == DoorLabel.LabelType.FINISHING
        if is_finishing:
            lock_val = self._resolve_lock_height_mm(ctx)
            hinge_vals = self._resolve_hinge_heights_mm(ctx)
            en_val = self._resolve_engraving_param(ctx, family_code)
            custom_kv = self._collect_customizer_kv_pairs(ctx, customizer_entries, family_code)
        else:
            lock_val = "0"
            hinge_vals = ["0"] * 5
            en_val = "0"
            custom_kv = []

        parts = [file_path, *dimensions, f"lock={lock_val}"]
        parts.extend(f"h{i + 1}={val}" for i, val in enumerate(hinge_vals))

        if is_finishing:
            if en_val and en_val != "0":
                parts.append(f"en={en_val}")
            for key, val in custom_kv:
                parts.append(f"{key}={val}")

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

        # Макрос замка (+ суффиксы от ручки, параметров и кастомизаторов в едином порядке)
        lock_code = self.resolve_lock_macro_name(ctx, customizer_entries, family_code=family_code)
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

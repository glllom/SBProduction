"""
Infrastructure for generating CNC macro libraries and machine control files
(apps.production.library).

Provides:
    - LibraryBuildScope: filter set (families, models, locks, hinges, fronts, customizers)
      for full or partial library rebuilds directly from Django models.
    - render_cnc_template / render_cnc_template_file: renders text CNC templates with
      Django template syntax and autoescape=False.
    - safe_path_segment: sanitizes path segments for Windows/CNC controllers.
    - MachineLibraryService: streams generated libraries to disk, ZIP files, or
      SpooledTemporaryFile for HTTP downloads.
"""

from __future__ import annotations

import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from django.template import Context, Engine

if TYPE_CHECKING:
    from apps.production.cnc.registry import BaseMachineDriver

# Dedicated Django template engine with HTML auto-escaping disabled for CNC output.
_CNC_TEMPLATE_ENGINE = Engine(autoescape=False)

# Disallowed path characters on Windows CNC controllers.
_INVALID_PATH_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_MULTISPACE_RE = re.compile(r'\s+')


def safe_path_segment(value: Any, fallback: str = 'unknown') -> str:
    """Sanitizes a string for safe use as a folder or file name on Windows CNC controllers."""
    raw = str(value or '').strip()
    cleaned = _INVALID_PATH_CHARS_RE.sub('_', raw)
    cleaned = _MULTISPACE_RE.sub(' ', cleaned).strip(' .')
    return cleaned or fallback


def render_cnc_template(template_source: str, context: dict[str, Any]) -> str:
    """Renders a CNC text template (PGM, XML, MPR, CIX, G-code) with autoescape disabled."""
    template = _CNC_TEMPLATE_ENGINE.from_string(template_source)
    return template.render(Context(context, autoescape=False))


def render_cnc_template_file(template_path: str | Path, context: dict[str, Any]) -> str:
    """Reads a CNC template file from disk and renders it."""
    source = Path(template_path).read_text(encoding='utf-8')
    return render_cnc_template(source, context)


@dataclass(frozen=True)
class LibraryBuildScope:
    """
    Scope of a CNC macro library rebuild.
    Empty/None filter fields include all active records; populated IDs narrow the build.
    """

    family_ids: tuple[int, ...] | None = None
    model_ids: tuple[int, ...] | None = None
    lock_ids: tuple[int, ...] | None = None
    hinge_ids: tuple[int, ...] | None = None
    front_ids: tuple[int, ...] | None = None
    customizer_ids: tuple[int, ...] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def is_partial(self) -> bool:
        """Returns True if at least one partial rebuild filter is active."""
        return any((
            self.family_ids,
            self.model_ids,
            self.lock_ids,
            self.hinge_ids,
            self.front_ids,
            self.customizer_ids,
        ))

    def get_families(self) -> Any:
        """Active ProductFamily queryset filtered by family_ids."""
        from apps.catalog.models import ProductFamily

        qs = ProductFamily.objects.filter(active=True).select_related('product_type').order_by('id')
        if self.family_ids:
            qs = qs.filter(id__in=self.family_ids)
        return qs

    def get_models(self) -> Any:
        """Active ProductModel queryset filtered by family_ids and model_ids."""
        from apps.catalog.models import ProductModel

        qs = ProductModel.objects.filter(active=True).select_related('product_family', 'series').order_by('id')
        if self.family_ids:
            qs = qs.filter(product_family_id__in=self.family_ids)
        if self.model_ids:
            qs = qs.filter(id__in=self.model_ids)
        return qs

    def get_locks(self) -> Any:
        """Active lock Hardware queryset filtered by lock_ids."""
        from apps.catalog.models import Hardware

        qs = Hardware.objects.filter(active=True, role=Hardware.HardwareRole.LOCK).order_by('id')
        if self.lock_ids:
            qs = qs.filter(id__in=self.lock_ids)
        return qs

    def get_hinges(self) -> Any:
        """Active hinge Hardware queryset filtered by hinge_ids."""
        from apps.catalog.models import Hardware

        qs = Hardware.objects.filter(active=True, role=Hardware.HardwareRole.HINGE).order_by('id')
        if self.hinge_ids:
            qs = qs.filter(id__in=self.hinge_ids)
        return qs

    def get_fronts(self) -> Any:
        """Active Front queryset filtered by front_ids."""
        from apps.catalog.models import Front

        qs = Front.objects.filter(active=True).select_related('series').order_by('id')
        if self.front_ids:
            qs = qs.filter(id__in=self.front_ids)
        return qs

    def get_customizers(self) -> Any:
        """Active Customizer queryset filtered by customizer_ids."""
        from apps.catalog.models import Customizer

        qs = Customizer.objects.filter(active=True).order_by('id')
        if self.customizer_ids:
            qs = qs.filter(id__in=self.customizer_ids)
        return qs

    def get_hardware_macros(self, role: str | None = None) -> Any:
        """CustomizerProductionData records linked to hardware items."""
        from apps.engineering.models import CustomizerProductionData

        qs = (
            CustomizerProductionData.objects.select_related('customizer', 'customizer__hardware')
            .filter(customizer__hardware__isnull=False)
            .order_by('id')
        )
        if role:
            qs = qs.filter(customizer__hardware__role=role)

        hw_ids: list[int] = []
        if self.lock_ids:
            hw_ids.extend(self.lock_ids)
        if self.hinge_ids:
            hw_ids.extend(self.hinge_ids)
        if hw_ids:
            qs = qs.filter(customizer__hardware_id__in=hw_ids)
        return qs.distinct()

    def get_perimeter_files(self) -> Any:
        """PerimeterProductionData records filtered by family_ids."""
        from apps.engineering.models import PerimeterProductionData

        qs = PerimeterProductionData.objects.prefetch_related('doors').order_by('id')
        if self.family_ids:
            qs = qs.filter(doors__id__in=self.family_ids).distinct()
        return qs

    def get_front_engravings(self) -> Any:
        """FrontProductionData records filtered by front_ids."""
        from apps.engineering.models import FrontProductionData

        qs = FrontProductionData.objects.select_related('front', 'front__series').order_by('id')
        if self.front_ids:
            qs = qs.filter(front_id__in=self.front_ids)
        return qs

    def get_customizer_macros(self) -> Any:
        """CustomizerProductionData records filtered by customizer_ids."""
        from apps.engineering.models import CustomizerProductionData

        qs = CustomizerProductionData.objects.select_related('customizer', 'customizer__hardware').order_by('id')
        if self.customizer_ids:
            qs = qs.filter(customizer_id__in=self.customizer_ids)
        return qs


@dataclass
class LibraryBuildResult:
    """Summary statistics for a library build or dry-run preview."""

    machine_code: str
    machine_label: str
    files_count: int = 0
    total_bytes: int = 0
    sample_paths: list[str] = field(default_factory=list)
    output_path: str | None = None

    @property
    def total_kb(self) -> float:
        return round(self.total_bytes / 1024.0, 2)

    @property
    def total_mb(self) -> float:
        return round(self.total_bytes / (1024.0 * 1024.0), 2)


class MachineLibraryService:
    """Streaming library builder for any CNC driver with supports_library = True."""

    # Threshold before spilling the temporary ZIP from RAM to disk (10 MB).
    SPOOL_MAX_MEMORY_BYTES: ClassVar[int] = 10 * 1024 * 1024

    @staticmethod
    def _ensure_supported(driver: BaseMachineDriver) -> None:
        if not driver.supports_library:
            raise ValueError(
                f"CNC driver '{driver.code}' ({driver.label}) does not support "
                f"automatic library generation (supports_library = False)."
            )

    @staticmethod
    def _normalize_rel_path(rel_path: str) -> str:
        """Normalizes a relative file path and prevents directory traversal ('..')."""
        cleaned = str(rel_path or '').replace('\\', '/').lstrip('/')
        parts = [p for p in cleaned.split('/') if p and p != '.']
        if not parts or any(p == '..' for p in parts):
            raise ValueError(f"Invalid relative library file path: '{rel_path}'")
        return '/'.join(parts)

    @classmethod
    def preview(
            cls,
            driver: BaseMachineDriver,
            scope: LibraryBuildScope | None = None,
            max_samples: int = 30,
    ) -> LibraryBuildResult:
        """Runs a dry-run generation without writing files and collects sample paths."""
        cls._ensure_supported(driver)
        active_scope = scope or LibraryBuildScope()
        result = LibraryBuildResult(machine_code=driver.code, machine_label=driver.label)

        for rel_path, content in driver.build_library(active_scope):
            norm_path = cls._normalize_rel_path(rel_path)
            result.files_count += 1
            result.total_bytes += len(content)
            if len(result.sample_paths) < max_samples:
                result.sample_paths.append(norm_path)

        return result

    @classmethod
    def build_to_directory(
            cls,
            driver: BaseMachineDriver,
            output_dir: str | Path,
            scope: LibraryBuildScope | None = None,
            clean: bool = False,
            max_samples: int = 30,
    ) -> LibraryBuildResult:
        """Streams the generated library into a directory on disk."""
        cls._ensure_supported(driver)
        active_scope = scope or LibraryBuildScope()

        root = Path(output_dir).resolve()
        if clean and root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True, exist_ok=True)

        result = LibraryBuildResult(
            machine_code=driver.code,
            machine_label=driver.label,
            output_path=str(root),
        )

        for rel_path, content in driver.build_library(active_scope):
            norm_path = cls._normalize_rel_path(rel_path)
            target = (root / norm_path).resolve()
            if root not in target.parents:
                raise ValueError(f"Path '{rel_path}' escapes target directory.")

            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

            result.files_count += 1
            result.total_bytes += len(content)
            if len(result.sample_paths) < max_samples:
                result.sample_paths.append(norm_path)

        return result

    @classmethod
    def _write_to_zip(
            cls,
            driver: BaseMachineDriver,
            zf: zipfile.ZipFile,
            scope: LibraryBuildScope,
            max_samples: int = 30,
    ) -> LibraryBuildResult:
        """Writes streamed driver files into an open ZipFile."""
        result = LibraryBuildResult(machine_code=driver.code, machine_label=driver.label)
        for rel_path, content in driver.build_library(scope):
            norm_path = cls._normalize_rel_path(rel_path)
            zf.writestr(norm_path, content)
            result.files_count += 1
            result.total_bytes += len(content)
            if len(result.sample_paths) < max_samples:
                result.sample_paths.append(norm_path)
        return result

    @classmethod
    def build_to_zip_file(
            cls,
            driver: BaseMachineDriver,
            zip_path: str | Path,
            scope: LibraryBuildScope | None = None,
            max_samples: int = 30,
    ) -> LibraryBuildResult:
        """Streams the generated library into a ZIP file on disk."""
        cls._ensure_supported(driver)
        active_scope = scope or LibraryBuildScope()

        target = Path(zip_path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(target, mode='w', compression=zipfile.ZIP_DEFLATED) as zf:
            result = cls._write_to_zip(driver, zf, active_scope, max_samples=max_samples)

        result.output_path = str(target)
        return result

    @classmethod
    def build_to_spooled_zip(
            cls,
            driver: BaseMachineDriver,
            scope: LibraryBuildScope | None = None,
            max_samples: int = 30,
    ) -> tuple[tempfile.SpooledTemporaryFile[bytes], LibraryBuildResult]:
        """Streams the generated library into a SpooledTemporaryFile for Django FileResponse."""
        cls._ensure_supported(driver)
        active_scope = scope or LibraryBuildScope()

        spooled: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(
            max_size=cls.SPOOL_MAX_MEMORY_BYTES,
        )
        try:
            with zipfile.ZipFile(spooled, mode='w', compression=zipfile.ZIP_DEFLATED) as zf:
                result = cls._write_to_zip(driver, zf, active_scope, max_samples=max_samples)
            spooled.seek(0)
            return spooled, result
        except Exception:
            spooled.close()
            raise

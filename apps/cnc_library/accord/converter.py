from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Optional

_ERRORS_RE = re.compile(r"\[ERRORS\]\s*=\s*(\d+)")


class WinxisoError(RuntimeError):
    """Ошибка компиляции .xxl -> .pgm утилитой Winxiso.exe."""


class WinxisoConverter:
    def __init__(
            self,
            exe_path: str | Path,
            bmp_path: Optional[str | Path] = None,
    ) -> None:
        self.exe_path = Path(exe_path).resolve()
        self.bmp_path = Path(bmp_path).resolve() if bmp_path else None

        if not self.exe_path.is_file():
            raise FileNotFoundError(f"Winxiso.exe не найден: {self.exe_path}")
        if self.bmp_path and not self.bmp_path.is_file():
            raise FileNotFoundError(f"Файл превью BMP не найден: {self.bmp_path}")

    def convert_file(self, xxl_path: Path, keep_xxl: bool = False) -> Path:
        xxl_path = xxl_path.resolve()
        pgm_path = xxl_path.with_suffix(".pgm")
        inf_path = xxl_path.with_suffix(".inf")

        cmd = [str(self.exe_path), xxl_path.name, "-s", "-i"]
        if self.bmp_path:
            cmd.append(f"-f{self.bmp_path}")

        proc = subprocess.run(
            cmd,
            cwd=str(xxl_path.parent),
            capture_output=True,
            text=True,
            check=False,
        )

        # Проверяем отчёт .inf от флага -i
        errors_count = 0
        inf_text = ""
        if inf_path.exists():
            inf_text = inf_path.read_text(encoding="cp1255", errors="replace")
            match = _ERRORS_RE.search(inf_text)
            if match:
                errors_count = int(match.group(1))
            inf_path.unlink(missing_ok=True)

        if proc.returncode != 0 or errors_count > 0 or not pgm_path.exists():
            raise WinxisoError(
                f"Ошибка конвертации {xxl_path}: "
                f"returncode={proc.returncode}, errors={errors_count}\n"
                f"INF: {inf_text.strip()}\n"
                f"STDERR: {proc.stderr.strip()}"
            )

        if not keep_xxl:
            xxl_path.unlink(missing_ok=True)

        return pgm_path

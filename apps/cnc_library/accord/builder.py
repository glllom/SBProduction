from __future__ import annotations

from typing import Dict, Iterable, List, Optional


class ProgramBuilder:
    """
    Собирает текст .xxl файла по секциям:
    заголовок -> параметры PAR (без дублей) -> тело программы.
    """

    def __init__(
            self,
            dx: float,
            dy: float,
            dz: float,
            tooling: str = "def.tlg",
    ) -> None:
        self._header = f'H DX={dx} DY={dy} DZ={dz} -AD C=0 T=0 R=100 *MM /"{tooling}"'
        self._params: Dict[str, str] = {}
        self._body: List[str] = []

    def add_param(
            self,
            name: str,
            default: int | float = 0,
            comment: Optional[str] = None,
    ) -> "ProgramBuilder":
        if name not in self._params:
            line = f"PAR {name}={default}"
            if comment:
                line += f' "{comment}"'
            self._params[name] = line
        return self

    def add_line(self, line: str) -> "ProgramBuilder":
        cleaned = line.strip()
        if cleaned:
            self._body.append(cleaned)
        return self

    def add_lines(self, lines: Iterable[str]) -> "ProgramBuilder":
        for line in lines:
            self.add_line(line)
        return self

    def build(self) -> str:
        sections: List[str] = [self._header]
        if self._params:
            sections.extend(self._params.values())
        if self._body:
            sections.extend(self._body)
        return "\n".join(sections) + "\n"

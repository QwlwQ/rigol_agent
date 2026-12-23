"""Load device-specific visual and prompt tuning data."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
import unicodedata
from typing import Any

import yaml


def load_visual_knowledge(path: str | Path | None = None) -> dict[str, Any]:
    root = Path(__file__).resolve().parents[1]
    source = Path(path) if path else root / "data" / "knowledge" / "DHO804" / "visual_knowledge.yaml"
    if not source.is_file():
        return {}
    return yaml.safe_load(source.read_text(encoding="utf-8")) or {}


def _name_key(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


class ComponentNames:
    """Resolve whole labels, including scoped captions. Never match a bare substring."""

    def __init__(self, visual, components=None):
        self.aliases = {}
        self.ambiguous = set()
        self.grid = {label for state in visual.get("screen_states", {}).values()
                     if isinstance(state, dict) for label in state.get("grid_items", [])}
        self.items = {name for name, item in visual.get("targets", {}).items()
                      if item.get("kind") == "measurement_item"}
        for group in (visual.get("targets", {}), visual.get("channels", {}), components or {}):
            for name, item in group.items():
                for alias in (name, *item.get("aliases", [])):
                    key = _name_key(str(alias))
                    if self.aliases.setdefault(key, name) != name:
                        self.ambiguous.add(key)
        for key in self.ambiguous:
            del self.aliases[key]

    def resolve(self, name: str) -> str:
        name = name.strip()
        key = _name_key(name)
        if key in self.ambiguous:
            raise ValueError(f"组件别名 {name!r} 对应多个目标，请指定唯一组件")
        if key in self.aliases:
            return self.aliases[key]
        # Remove only a complete, recognized location + role surrounding one
        # caption. A result, another menu, or an Option: ID must remain distinct.
        scoped = re.fullmatch(
            r"(?:(?:水平|垂直|其它|其他)?测量(?:面板|菜单|页(?:面)?)"
            r"(?:顶部|中|内|右侧|网格中)?的?)?[“‘「\"']?([^“”‘’「」\"']+?)[”’」\"']?"
            r"(页签|标签页|分类标签|选项卡|下拉(?:选择框|框|菜单)|测量项|参数项|按钮)", key)
        if scoped:
            label, role = scoped.groups()
            label = label.strip()
            canonical = self.aliases.get(label, label)
            if label not in self.ambiguous:
                if role.startswith("下拉") and canonical == "MeasurementSource":
                    return canonical
                if role in {"页签", "标签页", "分类标签", "选项卡"} and canonical in {"Vertical", "Horizontal", "Other"}:
                    return canonical
                if role in {"测量项", "参数项", "按钮"} and (canonical in self.items or label in self.grid):
                    return canonical
        # Compatibility with free-form plans. Only the complete card label
        # matches, never its menu, a result, a bare digit or an option value.
        card = re.fullmatch(
            r"(?:(?:屏幕)?(?:下方|底部)(?:通道栏)?的?\s*)?"
            r"(?:ch|(?:模拟)?通道(?:\s*ch)?)\s*([1-4])\s*(?:通道\s*)?(?:卡片|状态标签|页签)?"
            r"(?:\s*\((?:屏幕)?底部通道栏\))?", key)
        return f"CH{card[1]}" if card else name


@lru_cache(maxsize=1)
def _default_names():
    return ComponentNames(load_visual_knowledge())


def component_key(name: str) -> str:
    """Comparison key for IDs only, not display values, units or sources."""
    control, marker, value = name.partition("Option:")
    return _name_key(_default_names().resolve(control)) + marker + value


from pathlib import Path
import yaml
from knowledge.visual_knowledge import ComponentNames, load_visual_knowledge

class TargetKnowledge:
    def __init__(self, path=None, components_path=None):
        root = Path(__file__).resolve().parents[1]
        path = Path(path) if path else root / "data" / "knowledge" / "DHO804" / "visual_knowledge.yaml"
        components_path = Path(components_path) if components_path else root / "data" / "knowledge" / "DHO804" / "components.yaml"
        # Phase 2 deliberately removed the old fixed component YAML files.
        # Keep this adapter optional so the manual JSONL remains the source of
        # truth and the Phase 1 locator can still be used with arbitrary text.
        data = load_visual_knowledge(path) if path.is_file() else {}
        components_data = yaml.safe_load(components_path.read_text(encoding="utf-8")) if components_path.is_file() else {}
        data = data or {}
        components_data = components_data or {}
        self.targets = data.get("targets", {})
        self.channels = data.get("channels", {})
        self.global_prompt_rules = data.get("prompt_rules", [])
        self.screen_states = data.get("screen_states", {})
        self.grid_items = {label for page in self.screen_states.values() if isinstance(page, dict)
                           for label in page.get("grid_items", [])}
        self.operation_hints = data.get("operations", {})
        self.components = {item["name"]: item for item in components_data.get("components", [])}
        self.names = ComponentNames(data, self.components)
        self.aliases = self.names.aliases

    def resolve(self, target: str) -> str:
        return self.names.resolve(target)

    def is_measurement_item(self, target: str) -> bool:
        name = self.resolve(target)
        return name in self.grid_items or self.targets.get(name, {}).get("kind") == "measurement_item"

    def describe(self, target: str, state: str = "any") -> str:
        target = self.resolve(target)
        item = self.targets.get(target) or self.channels.get(target)
        if item and item.get("visual_description"):
            description = item["visual_description"]
            state_rules = item.get("state_rules", {})
            if state == "any":
                if "any" in state_rules:
                    description += "\n" + str(state_rules["any"])
                for state_name in ("on", "off"):
                    if state_name in state_rules:
                        description += f"\n{state_name} 状态判定：" + str(state_rules[state_name])
            elif state in state_rules:
                description += "\n" + str(state_rules[state])
            elif state in {"on", "off"}:
                description += f"\n要求目标处于 {state} 状态，并报告 observed_state。"
            for rule in item.get("prompt_rules", []):
                description += "\n" + str(rule)
            for rule in self.global_prompt_rules:
                description += "\n" + str(rule)
            return description
        component = self.components.get(target)
        if not component:
            return "未提供该目标的设备视觉映射；请根据图像直接判断，不要编造坐标。"
        kind = component.get("kind", "component")
        aliases = "、".join(str(value) for value in component.get("aliases", [])[:6])
        if kind == "channel":
            suffix = target[2:] if target.upper().startswith("CH") else target
            description = (f"Locate the channel control card for logical {target}. It belongs to the bottom "
                    f"channel-control strip and is usually identified by the visible channel number {suffix}. "
                    f"The literal text {target} may not be present; common semantic aliases include {aliases}.")
            if state == "on":
                description += " The requested state is ON/ENABLED. For the DHO804 channel strip, the enabled card colors are CH1 yellow, CH2 light blue/cyan, CH3 purple, and CH4 deep blue. A selected highlight is an additional focus indicator and is not the enabled-state color."
            elif state == "off":
                description += " The requested state is OFF/DISABLED. The card should be gray. An unselected card, dim appearance, or missing waveform is not sufficient by itself to prove OFF."
            else:
                description += " State is not constrained: locate the card regardless of whether it is selected or unselected, and report observed_state as on, off, or unknown."
            return description
        if kind == "measurement_category":
            description = (f"Locate the {target} measurement category/tab inside the measurement panel. "
                    f"It may use a Chinese or localized label; aliases include {aliases}.")
            return description
        if kind == "measurement":
            description = (f"Locate the {target} measurement item inside the currently visible measurement panel. "
                    f"It may use a localized label; aliases include {aliases}. Do not search outside the panel.")
            if state == "on":
                description += " Require the selected/enabled visual state, such as lighter text or a highlighted border."
            elif state == "off":
                description += " Require the unselected/disabled visual state, such as normal or dim text without the selected border."
            else:
                description += " State is not constrained: return the item whenever its label or icon can be located, and report observed_state as on, off, or unknown. Do not reject the item merely because its state is unclear."
            return description
        if kind == "menu":
            return (f"Locate the {target} menu or control in the DHO804 interface. "
                    f"It may use a localized label; aliases include {aliases}.")
        return f"Locate the logical component {target}. Visible aliases include {aliases}. Do not invent coordinates."
    def screen_prompt(self) -> str:
        """Return YAML-defined screen-state guidance for the VLM prompt."""
        lines = []
        for name, item in self.screen_states.items():
            if isinstance(item, dict):
                description = item.get("description", "")
                if description:
                    lines.append(f"{name}: {description}")
                    if item.get("grid_items"):
                        lines.append("该类网格示例（只抄录实际可见项）：" + "、".join(item["grid_items"]))
            elif item:
                lines.append(f"{name}: {item}")
        # The global localization rules ask for a bbox and found=false, which
        # contradict the screen classifier's JSON schema.
        return "\n".join(lines)

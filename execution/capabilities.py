"""Actual executor contracts. Device operation methods belong to manual evidence."""
from dataclasses import dataclass
from models.errors import AgentError

MANUAL_COMPLETION_MESSAGE = "当前机械臂暂不具备该功能，请手动完成后再继续。"


class UnsupportedCapabilityError(AgentError):
    pass


@dataclass(frozen=True)
class CapabilityNotice:
    supported: bool
    message: str = ""
    capability: str = ""


def available_tools():
    return [
        {"action": "click", "surface": "screen", "available": True,
         "description": "触控笔点击一个当前可见目标，等待运动反馈，再观察操作效果。"},
        {"action": "select", "surface": "screen", "available": True,
         "description": "通用下拉选择：核对当前值；必要时展开、定位指定选项、选择，再核对收起后的值。"},
        {"action": "observe", "surface": "screen/physical", "available": True,
         "description": "读取可见控件或结果的值、单位、信源及状态；可与操作步骤组合。"},
        {"action": "rotate", "surface": "physical", "available": False,
         "description": "夹爪旋钮接口预留；机械结构与旋转执行器尚未完成，不可调用。"},
    ]


def capability_for_request(text):
    # Compatibility API: wording alone cannot rule out a supported alternative.
    return CapabilityNotice(True)


def ensure_action_supported(action, target="", *, surface="screen"):
    if action == "observe":
        return
    if action in {"click", "点击", "press", "按下", "select"} and surface == "screen":
        return
    raise UnsupportedCapabilityError(f"动作 {action}（{surface}）未接入。{MANUAL_COMPLETION_MESSAGE}")


class ManualCompletionSkill:
    name = "manual_completion"

    def run(self, *_, **__):
        return MANUAL_COMPLETION_MESSAGE

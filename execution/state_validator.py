"""Evaluate typed visual conditions without inferring device procedures."""
import re
import unicodedata
from knowledge.visual_knowledge import component_key
from models.observation import MEASUREMENT_TABS, Observation

STATE_FIELDS = ("observed_state", "displayed_value", "enabled", "selected", "expanded", "visible", "unit", "source")


class StateValidator:
    @staticmethod
    def same_value(actual, expected):
        if not isinstance(actual, str) or not isinstance(expected, str):
            return False
        normalize = lambda value: re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))
        return bool(expected.strip()) and normalize(actual) == normalize(expected)

    @staticmethod
    def matches_page(expected, observed):
        return expected == observed or (expected == "measurement_panel" and observed in MEASUREMENT_TABS.values())

    @staticmethod
    def has_component_condition(expected):
        return any(expected.get(key) is not None for key in STATE_FIELDS)

    def evaluate(self, expected, observation):
        """True=confirmed, False=contradicted, None=insufficient observation."""
        if not isinstance(observation, Observation) or observation.tab_conflict:
            return None
        if isinstance(expected, str):
            expected = {"screen_state": expected}
        if hasattr(expected, "model_dump"):
            expected = expected.model_dump(exclude_none=True)
        if not isinstance(expected, dict):
            return None
        results = []
        if expected.get("screen_state"):
            confidence = observation.metadata.get("screen_evidence", {}).get("confidence")
            uncertain = observation.screen_state == "unknown" or (confidence is not None and confidence < expected.get("min_confidence", 0.7))
            if observation.screen_state == "measurement_panel" and expected["screen_state"] in MEASUREMENT_TABS.values():
                uncertain = True
            results.append(None if uncertain else
                           self.matches_page(expected["screen_state"], observation.screen_state))
        if self.has_component_condition(expected):
            items = [c for c in observation.components if component_key(c.target) == component_key(str(expected.get("target", "")))]
            if len(items) != 1 or items[0].confidence < expected.get("min_confidence", 0.7):
                results.append(None)
            else:
                item = items[0]
                for key in STATE_FIELDS:
                    wanted = expected.get(key)
                    if wanted is None:
                        continue
                    actual = getattr(item, key)
                    if actual is None or actual == "unknown":
                        results.append(None)
                    elif isinstance(wanted, bool):
                        results.append(actual is wanted)
                    else:
                        results.append(self.same_value(actual, wanted))
        if not results:
            return None
        return False if False in results else (None if None in results else True)

    def validate(self, expected, observation):
        if isinstance(expected, Observation):
            return self.matches_page(expected.screen_state, observation.screen_state) and all(
                self.validate({"target": c.target, "observed_state": c.observed_state}, observation)
                for c in expected.components)
        return self.evaluate(expected, observation) is True

    def transition(self, before, after, *, target, from_state=None, to_state=None):
        return (not from_state or self.validate({"target": target, "observed_state": from_state}, before)) and (
            not to_state or self.validate({"target": target, "observed_state": to_state}, after))

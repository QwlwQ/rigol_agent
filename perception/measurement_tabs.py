"""Same-frame checks for the centered DHO804 measurement panel, never click coordinates."""
from functools import lru_cache

import numpy as np
from PIL import Image

from knowledge.visual_knowledge import load_visual_knowledge
from models.observation import MEASUREMENT_TABS, Observation


_TAB_CENTERS = {page: .5 + (i - 1) * .16 for i, page in enumerate(MEASUREMENT_TABS.values())}


@lru_cache(maxsize=1)
def _grid_vocabulary():
    states = load_visual_knowledge()["screen_states"]
    return {page: set(states[page]["grid_items"]) for page in MEASUREMENT_TABS.values()}


def _underline(image):
    """Score thin green strokes across each tab, relative to the rectified screen."""
    try:
        with Image.open(image) as frame:
            w, h = frame.size
            if w < 480 or h < 300 or not 1.50 <= w / h <= 1.68:
                return None, {}
            # The centered tab strip spans about 48% of the full screen.
            strip = frame.crop((0, round(.177 * h), w, round(.217 * h))).convert("RGB")
    except OSError:
        return None, {}
    red, green, blue = np.asarray(strip, dtype=np.int16).transpose(2, 0, 1)
    mask = (green > 145) & (green - red > 32) & (green > blue)
    return _score_strip(mask, max(2, round(.006 * h)))


def _score_strip(mask, thickness):
    w = mask.shape[1]
    scores = {}
    filled = False
    for page, center in _TAB_CENTERS.items():
        region = mask[:, round((center - .07) * w):round((center + .07) * w)]
        # Count covered columns in a narrow sliding band. Reject solid fills.
        score = max(region[y:y + thickness].any(axis=0).mean()
                    for y in range(len(region) - thickness + 1))
        scores[page] = round(float(score), 3)
        filled |= bool(region.mean() > .30)
    first, second, _ = sorted(scores, key=scores.get, reverse=True)
    return (first if not filled and scores[first] >= .75 and scores[second] <= .30 else None), scores


def _in_tab_strip(component, image_size):
    """Check the detected box in the centered panel, never synthesize a click point."""
    w, h = image_size
    box = component.bbox
    cx, cy = (box.x_min + box.x_max) / (2 * w), (box.y_min + box.y_max) / (2 * h)
    center = _TAB_CENTERS[MEASUREMENT_TABS[component.target]]
    return (abs(cx - center) < .08 and .12 <= cy <= .20
            and box.x_max - box.x_min <= .21 * w and box.y_max - box.y_min <= .10 * h)


def review_measurement_tabs(obs: Observation, *, min_confidence=.7) -> Observation:
    """Resolve a mutually exclusive tab from this frame, never from the requested action."""
    raw = obs.screen_state
    if raw not in (*MEASUREMENT_TABS.values(), "measurement_panel"):
        return obs
    screen = obs.metadata.get("screen_evidence", {})
    line, scores = _underline(obs.image)
    names = {s.strip() for s in screen.get("measurement_items", [])}
    grids = [page for page, items in _grid_vocabulary().items() if len(items & names) >= 2]
    tabs = [c for c in obs.components if c.target in MEASUREMENT_TABS]
    selected = [MEASUREMENT_TABS[c.target] for c in tabs if c.selected is True
                and c.visible is not False and c.confidence >= min_confidence]
    review = {"raw_page": raw, "underline": line, "coverage": scores,
              "selected_pages": selected, "grid_pages": grids}
    obs.metadata["measurement_tab_review"] = review
    # The locator may mistake a visible target for the active tab. Only overrule
    # it when page classification, the unique pixel stroke and grid all agree.
    # This rule never applies to the independent measurement items below.
    strong = (line is not None and raw == line and grids == [line]
              and screen.get("confidence", 0) >= min_confidence)
    ambiguous = len({c.target for c in tabs}) != len(tabs) or len(selected) > 1
    if strong and tabs:
        unreliable = any(c.visible is not True or c.confidence < min_confidence
                         or not _in_tab_strip(c, obs.image_size) for c in tabs)
        if ambiguous or unreliable:
            review["reason"] = "分类标签候选重复、位置或可见性不可靠"
            ambiguous = True
        else:
            for tab in tabs:
                active = MEASUREMENT_TABS[tab.target] == line
                if tab.selected is not active:
                    review.setdefault("tab_updates", []).append({
                        "target": tab.target, "original_selected": tab.selected,
                        "original_state": tab.observed_state, "selected": active})
                    tab.selected = active
                    tab.observed_state = "on" if active else "off"
                    tab.evidence.append(f"同帧页面、下划线和参数网格一致：{line}，复核 selected={active}")
    # A missing line is not a vote against a tab. Never infer selected from
    # the requested action, and never let a single signal overwrite a page.
    corroborated = line and (selected == [line] or grids == [line])
    if corroborated and screen.get("confidence", 0) >= min_confidence:
        obs.screen_state = line
    if (obs.tab_conflict or ambiguous or (line and line != obs.screen_state)
            or (grids and grids != [obs.screen_state])):
        review["decision"] = "conflict"
        obs.screen_state = "unknown"
    elif raw != obs.screen_state or review.get("tab_updates"):
        review["decision"] = "corrected"
    else:
        review["decision"] = "confirmed" if line else "unchanged"
    review["resolved_page"] = obs.screen_state
    return obs

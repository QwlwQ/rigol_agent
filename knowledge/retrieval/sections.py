"""Build a small, read-only section tree from the ordered source snapshot."""
from collections import defaultdict
from dataclasses import dataclass, field
import re


_HEADING = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)[ \t]+(\S.{0,55})$", re.MULTILINE)


@dataclass
class Section:
    heading: str
    parent: "Section | None"
    parts: list[dict] = field(default_factory=list)


class ManualSections:
    """Each part ends before the next heading, including on a shared page."""

    def __init__(self, sources):
        self.by_chunk = defaultdict(list)
        path = {}
        current = None
        last_page = None
        # sources.json preserves the chunk order used to construct the index.
        for row in sources.values():
            if not row.get("chunk_id") or not row.get("pages"):
                continue
            page = row["pages"][0]
            if last_page is not None and page not in (last_page, last_page + 1):
                path.clear()
                current = None
            last_page = row["pages"][-1]
            text, start = row.get("text", ""), 0
            for match in _HEADING.finditer(text):
                number, title = match.groups()
                if "..." in title or "…" in title:
                    continue  # table of contents
                if "." not in number and not any(
                        line.strip("| ").replace(" ", "") == title.replace(" ", "")
                        for line in text.splitlines() if line.startswith("|")):
                    continue  # isolated numbers, units and diagram labels
                self._add_part(current, row, start, match.start())
                parent = number.rpartition(".")[0]
                path = {key: value for key, value in path.items() if number.startswith(key + ".")}
                current = Section(match.group(), path.get(parent))
                path[number] = current
                start = match.start()
            self._add_part(current, row, start, len(text))

    def _add_part(self, section, row, start, end):
        if not section:
            return
        text = row["text"]
        fragment = text[start:end].rstrip()
        if not fragment or re.fullmatch(r"\|[^\n]*\|", fragment):
            return
        refs = [ref for ref in row.get("source_refs", []) if ref.startswith("#/texts/")]
        # Never attribute a line to a Docling element if the mapping is ambiguous.
        offset = text.count("\n", 0, start)
        exact = len(text.splitlines()) == len(refs)
        part = dict(chunk_id=row["chunk_id"], pages=row["pages"], section=section.heading,
                    text_start=start, text=fragment[:800], truncated=len(fragment) > 800,
                    source_refs=refs[offset:offset + len(fragment[:800].splitlines())] if exact else [])
        section.parts.append(part)
        self.by_chunk[row["chunk_id"]].append((start, end, section))

    def expand(self, anchors):
        """Recover the section opening, bounded continuation and nearest parent introduction."""
        seen = set(anchors)
        for chunk_id, (position, length) in anchors.items():
            if position < 0:
                continue
            for start, end, section in self.by_chunk.get(chunk_id, []):
                if end <= position or start >= position + length:
                    continue
                parts = section.parts
                index = next(i for i, part in enumerate(parts) if part["chunk_id"] == chunk_id)
                candidates = [parts[0]]
                if section.parent and section.parent.parts:
                    candidates.append(section.parent.parts[0])
                candidates.extend(parts[index + 1:index + 3])
                for part in candidates:
                    if part["chunk_id"] in seen:
                        continue
                    seen.add(part["chunk_id"])
                    yield part.copy()
                    if len(seen) - len(anchors) >= 3:
                        return

"""Streaming filter for the answer (D-0101): removes `[n]` / `[n, m]` citation markers, puts a noun
where a marker was used as one, and withholds the hidden outcome tail, even when a marker or the
sentinel is split across tokens."""

import re

from app.modules.agent.prompts import OUTCOME_SENTINEL

# [1], [1, 2], [1-3], [1–3], [^1], [Source 1]
_NUMBERS = r"\d+(?:\s*[-,–]\s*\d+)*"
_MARK = rf"\[\s*(?:\^|source\s*)?{_NUMBERS}\s*\]"
_MARKER = re.compile(rf"\s?{_MARK}", re.IGNORECASE)
_CITED = re.compile(rf"\[\s*(?:\^|source\s*)?({_NUMBERS})\s*\]", re.IGNORECASE)

# FR-AGT-06: "According to [1], ..." needs a noun once the marker is gone.
_NOUN = "the documents"
_LEAD = (
    r"\b(?:according\s+to|based\s+(?:up)?on|per|(?:stated|noted|described|outlined|mentioned|shown"
    r"|defined|specified|given|listed|explained|indicated|detailed|provided|seen|found|discussed"
    r"|set\s+(?:out|forth))\s+(?:in|by))\s+"
)
_KIND = r"(?:context\s+)?(?:passage|source|document)s?\s+"
_AND = r"\s*(?:,\s*)?(?:(?:&|and|or)\s*)?"
_AS_NOUN = re.compile(
    # A name after the marker is the noun already: "According to [1] Credit Policy".
    rf"({_LEAD})(?:{_KIND})?{_MARK}(?:{_AND}{_MARK})*"
    r"(?!\s*\[)(?![ \t]+(?:(?-i:[A-Z])|[\d\"“'‘*_]|(?:section|clause|page|chapter)\b))",
    re.IGNORECASE,
)
_UNDECIDED = re.compile(
    rf"({_LEAD})(?:[a-z]*|context\s+[a-z]*|{_KIND})(?:{_MARK}{_AND})*(?:{_MARK}\s+[a-z]*|a|an|o|\[[^\]]*)?$",
    re.IGNORECASE,
)


# "what the rate is based on [1]" is a finished clause with an ordinary citation.
_WHAT_CLAUSE = re.compile(r"\bwhat\b[^.!?,\n]*$", re.IGNORECASE)


def _name_source(m: re.Match[str]) -> str:
    based = m[1].casefold().startswith("based")
    clause = based and _WHAT_CLAUSE.search(m.string, max(0, m.start() - 200), m.start())
    return m[0] if clause else f"{m[1]}{_NOUN}"


def _strip_markers(text: str) -> str:
    return _MARKER.sub("", _AS_NOUN.sub(_name_source, text))


_OUTCOME = re.compile(re.escape(OUTCOME_SENTINEL) + r"\s*([a-z_]+)")


class AnswerFilter:
    def __init__(self) -> None:
        self.raw = ""
        self._emitted = 0  # chars of the visible text already returned
        self._stopped = False

    def _visible(self, final: bool) -> str:
        text = self.raw
        cut = text.find(OUTCOME_SENTINEL)
        if cut >= 0:
            text = text[:cut].rstrip()
            self._stopped = True
        elif not final:
            # Hold back a possible start of the sentinel or an unfinished marker.
            hold = len(text)
            for k in range(len(OUTCOME_SENTINEL) - 1, 0, -1):
                if text.endswith(OUTCOME_SENTINEL[:k]):
                    hold = len(text) - k
                    break
            open_br = text.rfind("[")
            if open_br >= 0 and "]" not in text[open_br:]:
                hold = min(hold, open_br - (1 if open_br > 0 and text[open_br - 1] == " " else 0))
            if pending := _UNDECIDED.search(text):
                hold = min(hold, pending.end(1))
            # Trailing whitespace waits: it may precede the hidden tail.
            text = text[:hold].rstrip()
        return _strip_markers(text)

    def feed(self, piece: str) -> str:
        if self._stopped:
            self.raw += piece
            return ""
        self.raw += piece
        vis = self._visible(final=False)
        out = vis[self._emitted :] if len(vis) > self._emitted else ""
        self._emitted = max(self._emitted, len(vis))
        return out

    def finish(self) -> str:
        vis = self._visible(final=True).rstrip()
        out = vis[self._emitted :] if len(vis) > self._emitted else ""
        self._emitted = max(self._emitted, len(vis))
        return out

    @property
    def answer(self) -> str:
        return self._visible(final=True).strip()

    def cited(self, k: int) -> list[int]:
        nums: list[int] = []
        for group in _CITED.findall(self.raw):
            for part in group.split(","):
                ends = [int(x) for x in re.split(r"[-–]", part)]
                for n in range(ends[0], ends[-1] + 1):
                    if 1 <= n <= k and n not in nums:
                        nums.append(n)
        return sorted(nums)

    def outcome_label(self) -> str | None:
        m = _OUTCOME.search(self.raw)
        return m.group(1) if m else None


# NFR-GRD-02: the output rail checks whole sentences so the answer keeps streaming.
_SENTENCE_END = re.compile(r"[.!?](?:\s+)|\n+")


class SentenceBuffer:
    """Collects streamed text and releases it up to the last finished sentence."""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, piece: str) -> str:
        self._buf += piece
        end = 0
        for m in _SENTENCE_END.finditer(self._buf):
            end = m.end()
        done, self._buf = self._buf[:end], self._buf[end:]
        return done

    def flush(self) -> str:
        rest, self._buf = self._buf, ""
        return rest

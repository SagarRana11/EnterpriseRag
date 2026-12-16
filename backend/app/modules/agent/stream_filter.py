"""Streaming filter for the answer (D-0101): removes `[n]` / `[n, m]` citation markers and
withholds the hidden outcome tail, even when a marker or the sentinel is split across tokens."""

import re

from app.modules.agent.prompts import OUTCOME_SENTINEL

# [1], [1, 2], [1-3], [1–3], [^1], [Source 1]
_MARKER = re.compile(r"\s?\[\s*(?:\^|source\s*)?\d+(?:\s*[-,–]\s*\d+)*\s*\]", re.IGNORECASE)
_CITED = re.compile(r"\[\s*(?:\^|source\s*)?(\d+(?:\s*[-,–]\s*\d+)*)\s*\]", re.IGNORECASE)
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
            # Trailing whitespace waits: it may precede the hidden tail.
            text = text[:hold].rstrip()
        return _MARKER.sub("", text)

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

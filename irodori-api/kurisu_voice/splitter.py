import re


def _extend_boundary(text, end):
    while end < len(text) and text[end] in "。！？!?、，,」』】〕）)]":
        end += 1
    return end


def _delimiter_stack(text, boundary):
    pairs = {"「": "」", "『": "』", "（": "）", "(": ")", "【": "】", "[": "]"}
    reverse = {value: key for key, value in pairs.items()}
    stack = []
    for ch in text[:boundary + 1]:
        if ch in pairs:
            stack.append(ch)
        elif ch in reverse and reverse[ch] in stack:
            index = len(stack) - 1 - stack[::-1].index(reverse[ch])
            del stack[index:]
    return stack


def _protected_close(text, boundary, limit):
    pairs = {"「": "」", "『": "』", "（": "）", "(": ")", "【": "】", "[": "]"}
    stack = _delimiter_stack(text, boundary)
    if not stack:
        return None
    close_at = text.find(pairs[stack[-1]], boundary + 1)
    return close_at if 0 <= close_at < limit else None


def natural_cut(text, target, backtrack, preserve_dialogue=True, forward=20, hard_limit=None):
    target = min(len(text), max(1, int(target)))
    hard_limit = target if hard_limit is None else min(len(text), max(target, int(hard_limit)))
    backward = max(0, int(backtrack))
    forward = max(0, int(forward))
    lower_cut = max(1, target - backward)
    upper_cut = min(hard_limit, target + forward)
    candidates = {
        "sentence": [],
        "exclamation": [],
        "comma": [],
        "paragraph": [],
    }
    for index in range(lower_cut - 1, upper_cut):
        for reason, chars in (("sentence", "。"), ("exclamation", "！？!?"), ("comma", "、，,"), ("paragraph", "\n")):
            if text[index] not in chars:
                continue
            cut = _extend_boundary(text, index + 1)
            if preserve_dialogue:
                close_at = _protected_close(text, index, hard_limit)
                if close_at is not None:
                    cut = _extend_boundary(text, close_at + 1)
                elif _delimiter_stack(text, index):
                    # Do not choose a natural boundary inside an unfinished
                    # dialogue when its closing delimiter is within neither
                    # the search window nor the hard character limit.
                    continue
            if cut <= hard_limit:
                candidates[reason].append(cut)
            break
    for reason in ("sentence", "exclamation", "comma", "paragraph"):
        if candidates[reason]:
            return min(candidates[reason], key=lambda cut: (abs(cut - target), cut > target, cut)), reason
    return target, "hard"


def dialogue_blocks(text, enabled=True):
    if not enabled:
        return [(str(text), "end")]
    pattern = re.compile(r"(?<=[」』])([\s\u3000]*)(?=[「『])")
    blocks, position = [], 0
    for match in pattern.finditer(str(text)):
        part = str(text)[position:match.start()].strip()
        if part:
            blocks.append((part, "dialogue"))
        position = match.end()
    tail = str(text)[position:].strip()
    if tail:
        blocks.append((tail, "end"))
    return blocks


def stable_story_blocks(text, target):
    """Group complete Japanese sentences up to a quality target.

    This is a CPU-only planning step. A sentence longer than the target is kept
    intact here and is handled later by the normal hard-limit splitter.
    """
    source = str(text or "").strip()
    target = max(1, int(target or 1))
    if not source:
        return []
    sentences = [part for part in re.findall(r".*?(?:[。！？!?]+[」』】〕）)]*|$)", source, re.S) if part]
    blocks, current = [], ""
    for sentence in sentences:
        candidate = current + sentence
        if current and len(candidate.strip()) > target:
            blocks.append(current.strip())
            current = sentence
        else:
            current = candidate
    if current.strip():
        blocks.append(current.strip())
    return blocks


def _dialogue_depths_and_spans(text):
    """Return per-index nesting depth and top-level dialogue spans for 「」/『』."""
    pairs = {"「": "」", "『": "』"}
    reverse = {"」": "「", "』": "『"}
    stack = []
    depths = [0] * len(text)
    spans = []
    for idx, ch in enumerate(text):
        if ch in pairs:
            stack.append((ch, idx))
        elif ch in reverse and stack:
            for pos in range(len(stack) - 1, -1, -1):
                if stack[pos][0] == reverse[ch]:
                    _, start_idx = stack[pos]
                    del stack[pos:]
                    if not stack:
                        spans.append((start_idx, idx))
                    break
        depths[idx] = len(stack)
    return depths, spans


def _extend_boundary_clamped(text, end, max_chars):
    while end < len(text) and end < max_chars and text[end] in "。！？!?、，,」』】〕）)]":
        end += 1
    return end


def _split_chunk_once(remaining, max_chars, preserve_dialogue=True):
    """Choose the best split point <= max_chars closest to max_chars.

    Priority: sentence (。) -> exclamation (！？!?) -> comma (、，,) -> paragraph (\n) -> hard.
    When preserve_dialogue is True, prefers cuts where 「」/『』 nesting depth is 0;
    only cuts inside a dialogue span if no outside cut exists (e.g., single dialogue > max_chars).
    """
    max_chars = min(len(remaining), max(1, int(max_chars)))
    depths, spans = _dialogue_depths_and_spans(remaining)
    outside = {r: [] for r in ("sentence", "exclamation", "comma", "paragraph")}
    inside = {r: [] for r in ("sentence", "exclamation", "comma", "paragraph")}
    tiers = (
        ("sentence", "。"),
        ("exclamation", "！？!?"),
        ("comma", "、，,"),
        ("paragraph", "\n"),
    )
    for index in range(max_chars):
        ch = remaining[index]
        for reason, chars in tiers:
            if ch not in chars:
                continue
            cut = _extend_boundary_clamped(remaining, index + 1, max_chars)
            if cut <= 0 or cut > max_chars:
                break
            if depths[cut - 1] == 0:
                outside[reason].append(cut)
            else:
                inside[reason].append(cut)
            break

    if preserve_dialogue:
        for reason in ("sentence", "exclamation", "comma", "paragraph"):
            if outside[reason]:
                return max(outside[reason]), reason
        # If a complete 「...」/『...』 fits within max_chars and starts before max_chars
        # while crossing max_chars, cut right before its opener so it stays intact.
        for start_idx, end_idx in spans:
            if 0 < start_idx < max_chars <= end_idx and (end_idx - start_idx + 1) <= max_chars:
                return start_idx, "dialogue"

    pool = inside if preserve_dialogue else {
        r: outside[r] + inside[r] for r in ("sentence", "exclamation", "comma", "paragraph")
    }
    if not preserve_dialogue:
        for reason in ("sentence", "exclamation", "comma", "paragraph"):
            if pool[reason]:
                return max(pool[reason]), reason
    else:
        for reason in ("sentence", "exclamation", "comma", "paragraph"):
            if inside[reason]:
                return max(inside[reason]), reason

    return max_chars, "hard"


def split_text_for_engine(text, max_chars, preserve_dialogue=True):
    """Split text into chunks <= max_chars without splitting text that already fits."""
    remaining = str(text or "").strip()
    if not remaining:
        return []
    limit = max(1, int(max_chars))
    if len(remaining) <= limit:
        return [(remaining, "end")]
    chunks = []
    while len(remaining) > limit:
        cut, reason = _split_chunk_once(remaining, limit, preserve_dialogue=preserve_dialogue)
        piece = remaining[:cut].strip()
        if piece:
            chunks.append((piece, reason))
        remaining = remaining[cut:].strip()
        if not piece and remaining:
            # Guard against zero-progress if slice was whitespace-only
            chunks.append((remaining[:limit], "hard"))
            remaining = remaining[limit:].strip()
    if remaining:
        chunks.append((remaining, "end"))
    return chunks

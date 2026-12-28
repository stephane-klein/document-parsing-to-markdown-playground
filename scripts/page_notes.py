"""Match footnote calls with note texts, without any PDF link."""

from collections import defaultdict


def match_notes(calls, texts):
    """Return {call index: text index}.

    calls and texts are lists of (page, number) in reading order. The number is
    the printed one, as a string. Notes on the same page match first. The other
    notes match with the longest common sequence of numbers. So a wrong or a
    missing number does not shift the next notes.
    """
    pairs = {}
    free = defaultdict(list)
    for index, key in enumerate(texts):
        free[key].append(index)
    for index, key in enumerate(calls):
        if free[key]:
            pairs[index] = free[key].pop(0)
    used = set(pairs.values())
    left = [index for index in range(len(calls)) if index not in pairs]
    right = [index for index in range(len(texts)) if index not in used]
    # A book with footnotes keeps each text near its call.
    reach = 1 if len(pairs) > 0.8 * len(calls) else float("inf")

    def match(i, j):
        call_page, call_number = calls[left[i]]
        text_page, text_number = texts[right[j]]
        return call_number == text_number and 0 <= text_page - call_page <= reach

    rows, columns = len(left), len(right)
    best = [[0] * (columns + 1) for _ in range(rows + 1)]
    for i in range(rows - 1, -1, -1):
        for j in range(columns - 1, -1, -1):
            if match(i, j):
                best[i][j] = best[i + 1][j + 1] + 1
            else:
                best[i][j] = max(best[i + 1][j], best[i][j + 1])
    i = j = 0
    while i < rows and j < columns:
        if match(i, j) and best[i][j] == best[i + 1][j + 1] + 1:
            pairs[left[i]] = right[j]
            i, j = i + 1, j + 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs

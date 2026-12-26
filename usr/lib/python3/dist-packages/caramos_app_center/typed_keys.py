"""What a Vietnamese keyboard makes of an English name, and back. With Telex on, as CaramOS has it, "zoom" shows as "zôm"
and "office" as "ofice": the search box holds a word that no app has. keys() turns such a word back into the keys that
may have been typed for it, in Telex and in VNI, wherever the key of a tone or a mark was typed. Only the keys that start
a word of the names searched count (starts()), so a Vietnamese word leads nowhere: no app is called "booj" or "tie61ng".
Without GTK."""

from __future__ import annotations

import itertools
import re
import unicodedata
from collections.abc import Collection, Iterable

# The combining characters of a tone or a mark -> its key, in each typing method.
_GRAVE, _ACUTE, _HOOK, _TILDE, _DOT, _ROOF, _BREVE, _HORN = "\u0300\u0301\u0309\u0303\u0323\u0302\u0306\u031b"
TELEX = {_GRAVE: "f", _ACUTE: "s", _HOOK: "r", _TILDE: "x", _DOT: "j", _BREVE: "w", _HORN: "w"}   # _ROOF: the letter again
VNI = {_GRAVE: "2", _ACUTE: "1", _HOOK: "3", _TILDE: "4", _DOT: "5", _ROOF: "6", _BREVE: "8", _HORN: "7"}
_TONES = frozenset((_GRAVE, _ACUTE, _HOOK, _TILDE, _DOT))
# A key typed twice takes back what it did and stays once, where it was typed the second time: "office" shows as "ofice",
# "tasks" as "taks". The key of a tone also goes when another tone takes its place: "morse" shows as "moé".
_UNDONE = {"telex": frozenset("sfrxjaeodw"), "vni": frozenset("123456789")}
_TONE_KEYS = {"telex": "sfrxj", "vni": "12345"}
MAX_GONE = 2   # keys in one word that nothing on the screen shows
_VOWELS = frozenset("aeiouy")
_WORD = re.compile(r"\w+")
MAX_QUERIES = 6
MAX_LETTERS, MAX_MARKS = 30, 5   # a longer word, or one with more tones and marks, is no name typed by mistake


def starts(words: Iterable[str]) -> frozenset[str]:
    """Every beginning of the words (small letters without accents), what keys() goes by."""

    return frozenset(word[:end] for word in set(words) for end in range(1, len(word) + 1))


def _letters(word: str) -> list[tuple[str, str]]:
    """The letters of word, each with its combining characters; đ is d with a stroke of its own ("d")."""

    found: list[tuple[str, str]] = []
    for ch in unicodedata.normalize("NFD", word.casefold()):
        if unicodedata.combining(ch) and found:
            found[-1] = (found[-1][0], found[-1][1] + ch)
        elif ch == "đ":
            found.append(("d", "d"))
        else:
            found.append((ch, ""))
    return found


def _typed(letters: list[tuple[str, str]], method: str, known: Collection[str]) -> set[str]:
    """The keys of one method that start a known word. The word is built key by key, and given up as soon as no name
    starts like it."""

    base = [letter for letter, _marks in letters]
    first_vowel = next((i for i, letter in enumerate(base) if letter in _VOWELS), 0)
    extra: list[tuple[str, int]] = []   # a key of a tone or mark, and the letter it comes after
    for i, (letter, marks) in enumerate(letters):
        for mark in marks:
            if mark == "d":
                key = "d" if method == "telex" else "9"
            elif mark == _ROOF and method == "telex":
                key = letter
            else:
                key = (TELEX if method == "telex" else VNI).get(mark, "")
            if not key:
                return set()   # not a letter of Vietnamese ("ü", "ç")
            extra.append((key, first_vowel if mark in _TONES else i))
    if len(base) > MAX_LETTERS or len(extra) > MAX_MARKS:
        return set()
    # One w (7) for both letters of "ươ".
    horns = [n for n, (key, i) in enumerate(extra) if _HORN in letters[i][1] and key in "w7"]
    sets = [extra]
    if len(horns) == 2 and extra[horns[1]][1] == extra[horns[0]][1] + 1:
        sets.append([item for n, item in enumerate(extra) if n != horns[1]])
    found: set[str] = set()
    been: set[tuple] = set()

    def go(text: str, at: int, left: tuple[tuple[str, int], ...], gone: int = 0) -> None:
        if text and text not in known or (text, at, left, gone) in been:
            return
        been.add((text, at, left, gone))
        if at == len(base) and not left:
            found.add(text)
        for n, (key, after) in enumerate(left):
            if at > after:
                go(text + key, at, left[:n] + left[n + 1:], gone)
        if at < len(base):
            go(text + base[at], at + 1, left, gone)
            if base[at] in _UNDONE[method] and gone < MAX_GONE:
                go(text + base[at] * 2, at + 1, left, gone + 1)
            if base[at] == "u" and method == "telex" and any(item == ("w", at) for item in left):
                rest = list(left)   # "w" alone gives "ư" ("ưps")
                rest.remove(("w", at))
                go(text + "w", at + 1, tuple(rest), gone)
        if at > first_vowel and gone < MAX_GONE:
            for key in _TONE_KEYS[method]:
                if key in base[at:] or any(k in _TONE_KEYS[method] for k, _after in left):
                    go(text + key, at, left, gone + 1)

    for keys_left in sets:
        go("", 0, tuple(keys_left))
    return found


def keys(word: str, known: Collection[str]) -> list[str]:
    """The keys that may have been typed for the word shown, other than the word itself; the shortest first."""

    letters = _letters(word)
    found = _typed(letters, "telex", known) | _typed(letters, "vni", known)
    return sorted(found - {word.casefold(), "".join(letter for letter, _marks in letters)}, key=lambda k: (len(k), k))


def queries(text: str, known: Collection[str]) -> list[str]:
    """The searches that the words of text may have been typed for, without text itself: "wps ofice" -> "wps office"."""

    words = _WORD.findall(unicodedata.normalize("NFC", text.casefold()))
    choices = [[word, *keys(word, known)] for word in words]
    if all(len(choice) == 1 for choice in choices):
        return []
    found = itertools.islice(itertools.product(*choices), 1, MAX_QUERIES + 1)
    return [" ".join(choice) for choice in found]

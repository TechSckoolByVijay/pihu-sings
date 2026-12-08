"""Devanagari -> readable Hinglish (e.g. "मोह मोह के धागे" -> "moh moh ke dhaage").

Rule based and offline. Handles nukta letters, matras, anusvara/chandrabindu and
Hindi schwa deletion (the silent 'a' at word ends and in VC_CV positions).
Latin text passes through unchanged.
"""
from __future__ import annotations

import re
import unicodedata

VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri",
    "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऍ": "e", "ऑ": "o",
}
MATRAS = {
    "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॅ": "e", "ॉ": "o",
}
CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h",
}
NUKTA_FORMS = {"क": "q", "ख": "kh", "ग": "gh", "ज": "z", "फ": "f", "ड": "r", "ढ": "rh", "य": "y"}
PRECOMPOSED = {"क़": "क़", "ख़": "ख़", "ग़": "ग़", "ज़": "ज़", "ड़": "ड़", "ढ़": "ढ़", "फ़": "फ़", "य़": "य़"}
NUKTA, VIRAMA = "़", "्"
ANUSVARA, CHANDRABINDU, VISARGA = "ं", "ँ", "ः"
DIGITS = {chr(0x0966 + i): str(i) for i in range(10)}


def _units(word: str):
    """Split a Devanagari word into units: [consonant_latin|None, vowel_latin|'' (virama)|'a' (inherent), nasal]."""
    for k, v in PRECOMPOSED.items():
        word = word.replace(k, v)
    units = []
    i, n = 0, len(word)
    while i < n:
        ch = word[i]
        if ch in CONSONANTS:
            cons = CONSONANTS[ch]
            if i + 1 < n and word[i + 1] == NUKTA:
                cons = NUKTA_FORMS.get(ch, cons)
                i += 1
            vowel, inherent = "a", True
            if i + 1 < n and word[i + 1] in MATRAS:
                vowel, inherent = MATRAS[word[i + 1]], False
                i += 1
            elif i + 1 < n and word[i + 1] == VIRAMA:
                vowel, inherent = "", False
                i += 1
            units.append({"c": cons, "v": vowel, "inh": inherent, "nasal": ""})
        elif ch in VOWELS:
            units.append({"c": "", "v": VOWELS[ch], "inh": False, "nasal": ""})
        elif ch in (ANUSVARA, CHANDRABINDU):
            if units:
                units[-1]["nasal"] = "n"
        elif ch == VISARGA:
            if units:
                units[-1]["nasal"] += "h"
        elif ch in DIGITS:
            units.append({"c": DIGITS[ch], "v": "", "inh": False, "nasal": ""})
        elif ch in MATRAS:  # stray matra
            units.append({"c": "", "v": MATRAS[ch], "inh": False, "nasal": ""})
        elif unicodedata.category(ch).startswith("M"):
            pass
        else:
            units.append({"c": ch, "v": "", "inh": False, "nasal": ""})
        i += 1
    return units


def _word(word: str) -> str:
    if not re.search(r"[ऀ-ॿ]", word):
        return word
    u = _units(word)
    if not u:
        return word
    # schwa deletion: word-final
    if len(u) > 1 and u[-1]["inh"] and not u[-1]["nasal"]:
        u[-1]["v"] = ""
    # schwa deletion: medial, VC_CV, right to left
    for i in range(len(u) - 2, 0, -1):
        cur, prev, nxt = u[i], u[i - 1], u[i + 1]
        if (cur["inh"] and not cur["nasal"] and cur["c"] and prev["v"] and nxt["c"] and nxt["v"]
                and not (i + 1 < len(u) and nxt["v"] == "" )):
            cur["v"] = ""
    out = []
    for k, x in enumerate(u):
        v = x["v"]
        last = k == len(u) - 1
        if last and v == "aa":
            v = "a"
        elif last and v == "ee":
            v = "i"
        nasal = x["nasal"]
        if nasal.startswith("n") and k + 1 < len(u) and u[k + 1]["c"][:1] in ("p", "b", "m"):
            nasal = "m" + nasal[1:]
        out.append(x["c"] + v + nasal)
    return "".join(out)


def to_hinglish(text: str) -> str:
    return re.sub(r"[ऀ-ॿ]+", lambda m: _word(m.group(0)), text).replace("।", ".")


def is_devanagari(text: str) -> bool:
    return bool(re.search(r"[ऀ-ॿ]", text))


def normalize_for_match(text: str) -> str:
    """Loose Latin form used to align recognised words with pasted lyrics."""
    t = to_hinglish(text).lower()
    t = re.sub(r"[^a-z]", "", t)
    for a, b in (("aa", "a"), ("ee", "i"), ("oo", "u"), ("ph", "f"), ("w", "v"), ("z", "j"), ("q", "k")):
        t = t.replace(a, b)
    return t

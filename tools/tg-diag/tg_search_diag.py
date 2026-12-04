#!/usr/bin/env python3
"""Offline/online diagnostic for the NuvioTV Telegram search pipeline.

Why this exists
---------------
The app logs only *samples* of what it rejected (``TITLE_REJECT_SAMPLE``,
``SE_REJECT_SAMPLE``) and truncates at ``MAX_RESULTS = 40``. When a search
returns nothing, or returns the wrong series, the device cannot tell you
whether the problem is the query, TDLib's server-side search, the parser,
the scorer or the season/episode gate.

This script re-implements the decision path of
``app/src/main/java/com/nuvio/tv/data/repository/TelegramRepositoryImpl.kt``
step by step and prints **one line per message it saw**, with the exact
verdict and the reason. It queries the same server-side search the app uses
(either through TDLib or through Telethon), so it sees the same result set,
but without the app's cap.

It is a diagnostic tool, not production code: it is not part of the Android
build, it has no tests wired into Gradle, and it must never store Telegram
credentials in the repository.

What is mirrored (keep in sync after every upstream merge)
----------------------------------------------------------
=========================================  ==========================================
Kotlin                                     Python
=========================================  ==========================================
``TelegramRepositoryImpl`` constants       ``Constants``
``TelegramMediaParser.parse``              ``parse_media_name``
``TelegramMediaParser.matchTokens``        ``match_tokens``
``TelegramMediaParser.normalizeForMatch``  ``normalize_for_match``
``TelegramMediaParser.stripNoise``         ``strip_noise``
``TelegramMediaParser.subtitleHeadVariant``  ``subtitle_head_variant``
``TelegramMediaParser.subtitleTailVariant``  ``subtitle_tail_variant``
``TelegramMediaParser.deabbreviateTitle``  ``deabbreviate_title``
``TelegramTitleMatcher.score``             ``score_detail``
``TelegramTitleMatcher.bestScore``         ``best_score``
``buildCandidateTitles``                   ``build_candidate_titles``
``buildSearchQueries``                     ``build_search_queries``
``addToResultsIfMatch``                    ``evaluate_message``
``searchFolderContextChats``               ``FolderFallbackScan``
``languagePriorityScore``                  ``language_priority_score``
=========================================  ==========================================

Deliberate differences
----------------------
* No ``MAX_RESULTS`` truncation unless you ask for it: by default the script
  stops where the app stops, so the result set is comparable. ``--scan-all``
  keeps going to show what the app never gets to see.
* Non-video documents are reported as ``REJECTED_SIZE`` (the app's outcome)
  with ``detail="non-video"``; the app logs the same thing at DEBUG level.
* No credential storage, no file downloads, no playback, no writes to the
  session's local message database.

Usage
-----
    export TG_API_ID=1234567 TG_API_HASH=0123456789abcdef0123456789abcdef

    # 1. No network needed: see the queries the app would issue
    python3 tools/tg-diag/tg_search_diag.py queries \
        --title "El juego del calamar" --type series --season 1 --episode 1

    # 2. Log in once (QR or phone + 2FA), session cached in ~/.cache/nuvio-tg-diag
    python3 tools/tg-diag/tg_search_diag.py login --qr

    # 3. Reproduce the search and dump every verdict
    python3 tools/tg-diag/tg_search_diag.py search \
        --title "El juego del calamar" --alt "Squid Game" \
        --type series --season 1 --episode 1 --year 2021 --imdb tt10919420 \
        --jsonl /tmp/calamar.jsonl

    # 4. Offline: score a filename without touching the network
    python3 tools/tg-diag/tg_search_diag.py score \
        --title "El juego del calamar" --file "El.Juego.Del.Calamar.S01E01.1080p.mkv"

    # 5. Parity check of the ported scorer
    python3 tools/tg-diag/tg_search_diag.py selftest

Auth
----
``api_id``/``api_hash`` are read from ``TG_API_ID``/``TG_API_HASH`` (or
``--api-id``/``--api-hash``). They are the same ones entered by hand in the
TV at Settings -> Telegram; the APK never ships them.

Two MTProto backends are supported (``--backend auto|tdlib|telethon``):

* ``tdlib`` — talks to ``libtdjson`` and issues the *exact* same calls as the
  app (``searchMessages`` with ``chatId=0``). Highest fidelity. Needs a TDLib
  shared library for your platform: ``python3 -m pip install tdjson`` (bundles
  TDLib, but macOS wheels are arm64-only) or point ``TDJSON_PATH`` at a
  ``libtdjson`` you built/installed yourself.
* ``telethon`` — pure Python, installs anywhere (``python3 -m pip install
  telethon``). Uses ``messages.searchGlobal``/``messages.search``, which are
  the same server-side methods TDLib calls, so the result set is comparable.

``auto`` (default) picks ``tdlib`` when a library is found and falls back to
``telethon`` otherwise. Intel macOS has no TDLib wheel, so it lands on
``telethon``; Linux x86_64/arm64 and Apple Silicon do have one.

"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import getpass
import json
import math
import os
import platform
import re
import socket
import sys
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Constants (mirror TelegramRepositoryImpl.companion object)
# ---------------------------------------------------------------------------

SEARCH_LIMIT = 100
SEARCH_TIMEOUT_MS = 20_000
MIN_FILE_SIZE_BYTES_MOVIE = 50 * 1024 * 1024
MIN_FILE_SIZE_BYTES_SERIES = 20 * 1024 * 1024
MATCH_THRESHOLD = 0.70
MAX_TITLES_QUERIED = 6
MAX_RESULTS = 40
MAX_QUERY_TERMS = 14
MAX_QUERY_TERMS_WITH_EPISODE = 18
FOLDER_FALLBACK_CHAT_SEARCH_LIMIT = 24
FOLDER_FALLBACK_HISTORY_PAGE_SIZE = 80
FOLDER_FALLBACK_HISTORY_PAGES = 80
FOLDER_FALLBACK_CHAT_QUERY_LIMIT = 80
FOLDER_FALLBACK_CHAT_TITLE_THRESHOLD = 0.72
FOLDER_FALLBACK_RELAXED_CHAT_TITLE_THRESHOLD = 0.58

SEARCH_STOPWORDS = {
    "the", "a", "an", "of", "and", "to", "in", "on", "for", "with",
    "el", "la", "los", "las", "un", "una", "de", "del", "y", "en",
}

VIDEO_EXTENSIONS = {
    "mkv", "mp4", "avi", "mov", "wmv", "flv", "webm", "m4v", "mpg", "mpeg",
    "m2ts", "ts", "3gp",
}

EXCLUDED_NON_VIDEO_EXTENSIONS = {
    "cbz", "cbr", "cb7", "pdf", "epub", "mobi", "azw", "azw3", "djvu",
}

# ---------------------------------------------------------------------------
# TelegramMediaParser
# ---------------------------------------------------------------------------

MAX_SEASON = 100
MAX_EPISODE = 2000

SEASON_EPISODE_PATTERNS_NUMERIC = [
    re.compile(r"(?:^|[^A-Za-z0-9])S(\d{1,2})[\s._-]?E(\d{1,4})(?![0-9])", re.IGNORECASE),
    re.compile(r"(?<![0-9])(\d{1,2})[xX](\d{1,4})(?![0-9p])"),
]

SEASON_EPISODE_PATTERNS_LOCALIZED = [
    re.compile(
        r"Temporada\s+(\d{1,3})[^A-Za-z0-9]{0,20}(?:Cap[ií]tulo|Episodio|\bEp\b|\bCap\b)\s*(\d{1,4})",
        re.IGNORECASE,
    ),
    re.compile(r"(?:^|[^A-Za-z0-9])T(\d{1,2})[\s._-]*E(\d{1,4})(?![0-9])", re.IGNORECASE),
]

EPISODE_ONLY_PATTERNS = [
    re.compile(
        r"(?:^|[^A-Za-z0-9])(?:E|Ep|Episodio|Cap|Capitulo|Capítulo)[\s._-]{0,3}(\d{1,4})(?![0-9])",
        re.IGNORECASE,
    )
]

EPISODE_ONLY_PATTERNS_NUMERIC = [
    re.compile(r"(?:^|[^A-Za-z0-9])E[\s._-]{0,3}(\d{1,4})(?![0-9])", re.IGNORECASE),
]

QUALITY_PATTERN = re.compile(r"(?<![0-9A-Za-z])(2160|1080|720|480|360)[pi](?![0-9A-Za-z])", re.IGNORECASE)
YEAR_PATTERN = re.compile(r"(?<![0-9])(19\d{2}|20\d{2})(?![0-9])")
UHD_KEYWORD_PATTERN = re.compile(r"\b4k\b", re.IGNORECASE)

NOISE_WORDS = {
    "1080p", "720p", "480p", "2160p", "4k", "uhd", "hd", "fullhd", "hdr", "hdr10", "dv",
    "webdl", "web-dl", "web", "webrip", "bdrip", "brrip", "bluray", "blu-ray", "dvdrip",
    "dvd", "hdtv", "hdrip", "remux", "microhd", "x264", "x265", "h264", "h265", "hevc",
    "avc", "aac", "aac2", "aac5", "ac3", "eac3", "dts", "dtshd", "truehd", "atmos",
    "ddp", "dd5", "5ch", "2ch", "mp3", "dual", "latino", "castellano", "espanol",
    "español", "spanish", "ingles", "english", "sub", "subs", "subtitulado", "subtitulada",
    "vose", "vosee", "vosi", "vesre", "netflix", "nf", "amzn", "hmax", "atvp", "dsnp",
    "proper", "repack", "extended", "unrated", "criterion", "imax", "10bit", "8bit",
    "60fps", "hq", "vip", "mkv", "mp4", "avi", "dl", "dd", "ma", "hdrplus",
}

ARTICLES = {
    "el", "la", "los", "las", "un", "una", "unos", "unas",
    "the", "a", "an", "de", "del", "al", "of", "and", "y",
}

_PARENS_PATTERN = re.compile(r"[(\[{}].*?[)\]}]")
_DASH_PATTERN = re.compile(r"[\-–—_]+")
_SPACE_PATTERN = re.compile(r"\s+")
_TOKEN_SPLIT_PATTERN = re.compile(r"\s+")
_SUBTITLE_SPLIT_PATTERN = re.compile(r"\s*[:–—]\s*|\s+-\s+")
# Kotlin: (?<=\p{L})\.(?=\p{L}); \p{L} is not available in Python's re.
_DOTTED_LETTERS_PATTERN = re.compile(r"(?<=[^\W\d_])\.(?=[^\W\d_])")
# Kotlin: [^\p{L}\p{N}]+ (underscore is a separator there, a word char here).
_NON_ALNUM_SPLIT_PATTERN = re.compile(r"[\W_]+")
_NON_MATCH_CHARS_PATTERN = re.compile(r"[^0-9a-z]+")


@dataclass
class Parsed:
    raw_name: str
    clean_title: str
    season: Optional[int]
    episode: Optional[int]
    quality: Optional[str]
    year: Optional[int]


def _strip_tags(text: str) -> str:
    """Drops the combining marks Kotlin removes with ``\\p{Mn}+``."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def normalize_for_match(value: str) -> str:
    lowered = unicodedata.normalize("NFD", value.lower())
    stripped = _strip_tags(lowered)
    return _NON_MATCH_CHARS_PATTERN.sub(" ", stripped).strip()


def match_tokens(value: str) -> list[str]:
    return [
        token
        for token in normalize_for_match(value).split(" ")
        if token and token not in ARTICLES and token not in NOISE_WORDS
    ]


def _detect_uhd_keyword(value: str) -> Optional[str]:
    return "4K" if UHD_KEYWORD_PATTERN.search(value) else None


def strip_noise(source: str) -> str:
    text = _PARENS_PATTERN.sub(" ", source)

    years = list(YEAR_PATTERN.finditer(text))
    if years:
        last = years[-1]
        text = text[: last.start()] + " " + text[last.end():]

    quality = QUALITY_PATTERN.search(text)
    if quality:
        text = text[: quality.start()] + " " + text[quality.end():]

    text = _DASH_PATTERN.sub(" ", text)

    kept: list[str] = []
    for token_raw in _TOKEN_SPLIT_PATTERN.split(text):
        token = token_raw.strip(",;:-.!¡?¿")
        if not token:
            continue
        bare = _strip_tags(unicodedata.normalize("NFD", token.strip("'\"").lower()))
        if not bare or len(bare) > 30 or not any(ch.isalnum() for ch in bare):
            continue
        if bare in NOISE_WORDS:
            continue
        kept.append(token_raw)

    joined = " ".join(kept).strip().strip("-:,")
    if joined:
        return joined
    return re.sub(r"[._]+", " ", source.rsplit(".", 1)[0] if "." in source else source).strip()


def parse_media_name(raw_name: str, localized: bool = True) -> Parsed:
    if "." in raw_name:
        without_extension = raw_name.rsplit(".", 1)[0]
    else:
        without_extension = raw_name
    without_extension = without_extension.replace("_", " ").replace(".", " ")

    patterns = SEASON_EPISODE_PATTERNS_NUMERIC + (
        SEASON_EPISODE_PATTERNS_LOCALIZED if localized else []
    )

    season: Optional[int] = None
    episode: Optional[int] = None
    title_source = without_extension

    match = None
    for pattern in patterns:
        match = pattern.search(without_extension)
        if match:
            break

    if match is not None:
        raw_season = int(match.group(1)) if match.group(1).isdigit() else None
        raw_episode = int(match.group(2)) if match.group(2).isdigit() else None
        parsed_season = raw_season if raw_season is not None and 1 <= raw_season <= MAX_SEASON else None
        parsed_episode = raw_episode if raw_episode is not None and 1 <= raw_episode <= MAX_EPISODE else None
        if parsed_season is not None and parsed_episode is not None:
            season = parsed_season
            episode = parsed_episode
            if match.start() > 0:
                title_source = without_extension[: match.start()]
            else:
                title_source = without_extension[match.end():].lstrip(" -_.:[]()")
                if not title_source:
                    title_source = without_extension
    else:
        episode_patterns = EPISODE_ONLY_PATTERNS if localized else EPISODE_ONLY_PATTERNS_NUMERIC
        episode_match = None
        for pattern in episode_patterns:
            episode_match = pattern.search(without_extension)
            if episode_match:
                break
        if episode_match is not None:
            raw_episode = int(episode_match.group(1))
            if 1 <= raw_episode <= MAX_EPISODE:
                episode = raw_episode
                if episode_match.start() > 0:
                    title_source = without_extension[: episode_match.start()]

    quality_match = QUALITY_PATTERN.search(title_source) or QUALITY_PATTERN.search(without_extension)
    quality = quality_match.group(0).lower() if quality_match else _detect_uhd_keyword(without_extension)

    year_matches = list(YEAR_PATTERN.finditer(title_source))
    year = int(year_matches[-1].group(1)) if year_matches else None

    cleaned = strip_noise(title_source)

    if quality is not None:
        quality = "4K" if quality in ("2160p", "2160i") else quality

    return Parsed(
        raw_name=raw_name,
        clean_title=cleaned,
        season=season,
        episode=episode,
        quality=quality,
        year=year,
    )


def subtitle_head_variant(title: str) -> Optional[str]:
    head = _SUBTITLE_SPLIT_PATTERN.split(title)[0].strip()
    if not head or head.lower() == title.strip().lower():
        return None
    if len(match_tokens(head)) < 2:
        return None
    return head


def subtitle_tail_variant(title: str) -> Optional[str]:
    parts = [part.strip() for part in _SUBTITLE_SPLIT_PATTERN.split(title) if part.strip()]
    if len(parts) < 2:
        return None
    tail = parts[-1]
    if tail.lower() == title.strip().lower():
        return None
    if len(match_tokens(tail)) < 2:
        return None
    return tail


def deabbreviate_title(title: str) -> Optional[str]:
    merged = _DOTTED_LETTERS_PATTERN.sub("", title)
    cleaned = _SPACE_PATTERN.sub(" ", merged.strip().rstrip(". "))
    if not cleaned or cleaned.lower() == title.strip().lower():
        return None
    return cleaned


# ---------------------------------------------------------------------------
# TelegramTitleMatcher
# ---------------------------------------------------------------------------

CONTAINMENT_WEIGHT = 1.0
LEVENSHTEIN_WEIGHT = 0.9

SPANISH_SYNONYMS = {
    "master": {"maestro", "masters"},
    "masters": {"master", "maestros"},
    "universe": {"universo"},
    "universo": {"universe"},
    "man": {"hombre"},
    "woman": {"mujer"},
    "day": {"dia"},
    "night": {"noche"},
    "death": {"muerte"},
    "truth": {"verdad"},
}


def levenshtein_ratio(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    previous = list(range(len(b) + 1))
    current = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        current[0] = i
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            current[j] = min(current[j - 1] + 1, previous[j] + 1, previous[j - 1] + cost)
        previous = list(current)
    return 1.0 - previous[len(b)] / max(len(a), len(b))


def score_detail(expected_title: str, candidate_clean_title: str) -> dict[str, Any]:
    """Full breakdown of ``TelegramTitleMatcher.score``."""
    expected_tokens = match_tokens(expected_title)
    candidate_tokens = match_tokens(candidate_clean_title)

    if not expected_tokens or not candidate_tokens:
        return {
            "score": 0.0,
            "overlap": 0.0,
            "levenshtein": 0.0,
            "penalty": 0.0,
            "expected_tokens": expected_tokens,
            "candidate_tokens": candidate_tokens,
            "bytes_extra": [],
            "bytes_missing": [],
        }

    expected_set = set(expected_tokens)
    candidate_set = set(candidate_tokens)

    matched = sum(
        1
        for token in expected_set
        if token in candidate_set
        or any(syn in candidate_set for syn in SPANISH_SYNONYMS.get(token, set()))
    )
    overlap = matched / len(expected_set)

    normalized_expected = " ".join(expected_tokens)
    normalized_candidate = " ".join(candidate_tokens)
    levenshtein = levenshtein_ratio(normalized_expected, normalized_candidate)

    base = max(overlap * CONTAINMENT_WEIGHT, levenshtein * LEVENSHTEIN_WEIGHT)

    extra_tokens = len(candidate_set - expected_set)
    penalty = math.sqrt(len(expected_set) / (len(expected_set) + extra_tokens))

    score = min(1.0, max(0.0, base * penalty))

    return {
        "score": score,
        "overlap": overlap,
        "levenshtein": levenshtein,
        "penalty": penalty,
        "expected_tokens": expected_tokens,
        "candidate_tokens": candidate_tokens,
        "bytes_extra": sorted(candidate_set - expected_set),
        "bytes_missing": sorted(expected_set - candidate_set),
    }


def score(expected_title: str, candidate_clean_title: str) -> float:
    return score_detail(expected_title, candidate_clean_title)["score"]


def best_score_detail(expected_titles: Sequence[str], candidate_clean_title: str) -> dict[str, Any]:
    best: Optional[dict[str, Any]] = None
    for title in expected_titles:
        if not title.strip():
            continue
        detail = score_detail(title, candidate_clean_title)
        if best is None or detail["score"] > best["score"]:
            best = dict(detail, expected_title=title)
    if best is None:
        return {
            "score": 0.0,
            "expected_title": None,
            "overlap": 0.0,
            "levenshtein": 0.0,
            "penalty": 0.0,
            "expected_tokens": [],
            "candidate_tokens": match_tokens(candidate_clean_title),
            "bytes_extra": [],
            "bytes_missing": [],
        }
    return best


def best_score(expected_titles: Sequence[str], candidate_clean_title: str) -> float:
    return best_score_detail(expected_titles, candidate_clean_title)["score"]


# ---------------------------------------------------------------------------
# Query construction (mirror buildCandidateTitles / buildSearchQueries)
# ---------------------------------------------------------------------------

YEAR_INLINE_PATTERN = re.compile(r"\b(19|20)\d{2}\b")
SEQUEL_MARKER_PATTERN = re.compile(r"\s+(?:part\s+)?(?:\d+|[ivxlcdm]{1,6})$", re.IGNORECASE)
IMDB_ID_PATTERN = re.compile(r"tt\d{7,9}")
# "1×1" uses U+00D7, which TelegramMediaParser's [xX] S/E patterns do not accept.
SEASON_WITH_MULTIPLICATION_SIGN = re.compile(r"\d\s*[×✕⨯]\s*\d")


def title_acronym(title: str) -> Optional[str]:
    initials = "".join(
        token[0].upper()
        for token in _NON_ALNUM_SPLIT_PATTERN.split(title)
        if token and token[0].isalnum()
    )
    if not (2 <= len(initials) <= 8):
        return None
    if initials.lower() == title.lower():
        return None
    return initials


def build_candidate_titles(titles: Sequence[str]) -> list[str]:
    expanded: list[str] = []
    for title in titles:
        expanded.append(title)
        head = subtitle_head_variant(title)
        if head is not None:
            expanded.append(head)

    deabbreviated: list[str] = []
    for title in expanded:
        deabbreviated.append(title)
        short = deabbreviate_title(title)
        if short is not None:
            deabbreviated.append(short)

    with_acronyms: list[str] = []
    for title in deabbreviated:
        with_acronyms.append(title)
        acronym = title_acronym(title)
        if acronym is not None and len(acronym) >= 3:
            with_acronyms.append(acronym)

    with_tails: list[str] = []
    for title in with_acronyms:
        with_tails.append(title)
        tail = subtitle_tail_variant(title)
        if tail is not None:
            with_tails.append(tail)

    seen: set[str] = set()
    result: list[str] = []
    for title in with_tails:
        if not title.strip():
            continue
        key = normalize_for_match(title)
        if key in seen:
            continue
        seen.add(key)
        result.append(title)
    return result


def build_episode_terms(
    season: Optional[int],
    episode: Optional[int],
    localized: bool = True,
) -> list[str]:
    s = season if season is not None and season > 0 else None
    e = episode if episode is not None and episode > 0 else None
    if s is None or e is None:
        return []

    season2 = str(s).zfill(2)
    episode2 = str(e).zfill(2)

    terms: "OrderedDict[str, None]" = OrderedDict()
    terms[f"S{season2}E{episode2}"] = None
    terms[f"S{s}E{e}"] = None
    terms[f"{s}x{episode2}"] = None
    terms[f"{season2}x{episode2}"] = None
    terms[f"E{episode2}"] = None
    if localized:
        terms[f"Ep {e}"] = None
        terms[f"Cap {e}"] = None
    return list(terms.keys())


def query_variants(raw_title: str, episode_terms: Sequence[str]) -> list[str]:
    base = raw_title.strip()
    if not base:
        return []

    variants: "OrderedDict[str, None]" = OrderedDict()
    variants[base] = None

    acronym = title_acronym(base)
    if acronym is not None and len(acronym) >= 3:
        variants[acronym] = None

    without_year = _SPACE_PATTERN.sub(" ", YEAR_INLINE_PATTERN.sub(" ", base)).strip()
    if without_year:
        variants[without_year] = None

    without_sequel = SEQUEL_MARKER_PATTERN.sub("", without_year).strip()
    if without_sequel:
        variants[without_sequel] = None

    normalized_tokens = [
        token
        for token in normalize_for_match(without_sequel).split(" ")
        if token and len(token) > 2 and token not in SEARCH_STOPWORDS
    ]

    if len(normalized_tokens) >= 2:
        variants[" ".join(normalized_tokens)] = None
        variants[" ".join(normalized_tokens[-2:])] = None

    if episode_terms:
        base_variants = list(variants.keys())[:2]
        for variant in base_variants:
            for episode_term in list(episode_terms)[:3]:
                variants[f"{variant} {episode_term}"] = None

    return list(variants.keys())


def build_episode_boost_queries(
    candidate_titles: Sequence[str],
    episode_terms: Sequence[str],
    normalized_imdb_id: Optional[str],
) -> list[str]:
    if not candidate_titles or not episode_terms:
        return []
    title_seeds = list(candidate_titles)[:3]
    episode_seeds = list(episode_terms)[:3]
    queries: "OrderedDict[str, None]" = OrderedDict()
    for title in title_seeds:
        for episode_term in episode_seeds:
            queries[f"{title} {episode_term}"] = None
            if normalized_imdb_id:
                queries[f"{title} {episode_term} {normalized_imdb_id}"] = None
    return list(queries.keys())


def build_interleaved_queries(per_title_variants: Sequence[Sequence[str]], max_queries: int) -> list[str]:
    dedup: "OrderedDict[str, None]" = OrderedDict()
    index = 0
    while len(dedup) < max_queries:
        added_in_round = False
        for variants in per_title_variants:
            if index >= len(variants):
                continue
            query = variants[index]
            if normalize_for_match(query) and query not in dedup:
                dedup[query] = None
                added_in_round = True
                if len(dedup) >= max_queries:
                    break
        if not added_in_round:
            break
        index += 1
    return list(dedup.keys())


def normalize_imdb_id(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    clean = raw.strip().lower()
    return clean if IMDB_ID_PATTERN.fullmatch(clean) else None


def build_search_queries(
    candidate_titles: Sequence[str],
    imdb_id: Optional[str],
    season: Optional[int],
    episode: Optional[int],
    localized: bool = True,
) -> list[str]:
    normalized_imdb_id = normalize_imdb_id(imdb_id)

    episode_terms = build_episode_terms(season, episode, localized)
    max_query_terms = MAX_QUERY_TERMS_WITH_EPISODE if episode_terms else MAX_QUERY_TERMS

    episode_boost_queries = build_episode_boost_queries(
        candidate_titles=candidate_titles,
        episode_terms=episode_terms,
        normalized_imdb_id=normalized_imdb_id,
    )

    per_title_variants = [query_variants(title, episode_terms) for title in candidate_titles]

    if normalized_imdb_id is None:
        interleaved = build_interleaved_queries(per_title_variants, max_query_terms)
        return _dedup_queries(episode_boost_queries + interleaved)[:max_query_terms]

    imdb_aware = []
    for variants in per_title_variants:
        entries: list[str] = []
        for variant in variants:
            entries.append(f"{variant} {normalized_imdb_id}")
            entries.append(variant)
        imdb_aware.append(entries)

    interleaved = build_interleaved_queries(imdb_aware, max_query_terms)
    return _dedup_queries(episode_boost_queries + interleaved + [normalized_imdb_id])[:max_query_terms]


def _dedup_queries(queries: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for query in queries:
        key = normalize_for_match(query)
        if key in seen:
            continue
        seen.add(key)
        result.append(query)
    return result


def build_chat_episode_search_terms(
    season: Optional[int],
    episode: Optional[int],
    episode_terms: Sequence[str],
    localized: bool = True,
) -> list[str]:
    s = season if season is not None and season > 0 else None
    e = episode if episode is not None and episode > 0 else None
    if s is None or e is None:
        return list(episode_terms)[:4]

    season2 = str(s).zfill(2)
    episode2 = str(e).zfill(2)
    terms: "OrderedDict[str, None]" = OrderedDict()
    terms[f"{s}x{episode2}"] = None
    terms[f"{s}x{e}"] = None
    terms[f"S{season2}E{episode2}"] = None
    terms[f"S{s}E{e}"] = None
    if localized:
        terms[f"T{season2}E{episode2}"] = None
    return list(terms.keys())


# ---------------------------------------------------------------------------
# Verdict logic (mirror addToResultsIfMatch)
# ---------------------------------------------------------------------------

ACCEPTED = "ACCEPTED"
DUPLICATE = "DUPLICATE"
REJECTED_SIZE = "REJECTED_SIZE"
REJECTED_TITLE = "REJECTED_TITLE"
REJECTED_SEASON_EPISODE = "REJECTED_SEASON_EPISODE"
REJECTED_SERIES = "REJECTED_SERIES"


@dataclass
class MessageFile:
    chat_id: int
    message_id: int
    file_id: int
    file_name: str
    size_bytes: int
    mime_type: Optional[str] = None
    caption: str = ""
    content_type: str = ""
    date: Optional[int] = None


@dataclass
class Settings:
    series_i18n: bool = True
    discard_series_in_movies: bool = True
    allow_channel_context: bool = True


@dataclass
class Verdict:
    outcome: str
    detail: str = ""
    score: float = 0.0
    match_score: float = 0.0
    parsed: Optional[Parsed] = None
    score_detail: Optional[dict[str, Any]] = None
    channel_context_score: Optional[float] = None
    effective_season: Optional[int] = None
    effective_episode: Optional[int] = None


def is_playable_video_document(file_name: str, mime_type: Optional[str]) -> tuple[bool, str]:
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    if ext:
        if ext in EXCLUDED_NON_VIDEO_EXTENSIONS:
            return False, f"non-video ext={ext}"
        if ext in VIDEO_EXTENSIONS:
            return True, ""
    mime = (mime_type or "").lower()
    if mime.startswith("video/"):
        return True, ""
    if mime.startswith("application/"):
        if ext in VIDEO_EXTENSIONS:
            return True, ""
        return False, f"application mime={mime} ext={ext or '-'}"
    return False, f"unsupported mime={mime or '-'} ext={ext or '-'}"


def infer_episode_from_bare_number(file_name: str) -> Optional[int]:
    base_name = file_name.rsplit(".", 1)[0] if "." in file_name else file_name
    base_name = base_name.replace("_", " ").replace(".", " ")

    starts = re.match(r"^\s*0?(\d{1,3})(?:\D|$)", base_name)
    if starts:
        value = int(starts.group(1))
        if 1 <= value <= 200:
            return value

    candidates = [
        int(match.group(1))
        for match in re.finditer(r"(?:^|\D)0?(\d{1,3})(?:\D|$)", base_name)
        if 1 <= int(match.group(1)) <= 200
    ]
    return candidates[0] if len(candidates) == 1 else None


def contains_requested_season_token(file_name: str, season: int, localized: bool = True) -> bool:
    s = str(season)
    s2 = str(season).zfill(2)
    normalized = normalize_for_match(file_name)

    patterns = [
        re.compile(rf"\bs{s}\b", re.IGNORECASE),
        re.compile(rf"\bs{s2}\b", re.IGNORECASE),
        re.compile(rf"\bt{s}\b", re.IGNORECASE),
        re.compile(rf"\bt{s2}\b", re.IGNORECASE),
        re.compile(rf"\b{s}\s*x\s*\d{{1,3}}\b", re.IGNORECASE),
        re.compile(rf"\b{s2}\s*x\s*\d{{1,3}}\b", re.IGNORECASE),
    ]
    if localized:
        patterns.append(re.compile(rf"\btemporada\s+{s}\b", re.IGNORECASE))
        patterns.append(re.compile(rf"\bseason\s+{s}\b", re.IGNORECASE))
    return any(pattern.search(normalized) for pattern in patterns)


def infer_episode_from_compact_season_token(file_name: str, season: int) -> Optional[int]:
    tokens = [
        token
        for token in normalize_for_match(file_name).split(" ")
        if 3 <= len(token) <= 4 and token.isdigit()
    ]
    if not tokens:
        return None

    season1 = str(season)
    season2 = str(season).zfill(2)

    candidates: list[int] = []
    for token in tokens:
        value: Optional[int] = None
        if len(token) == 3 and token.startswith(season1):
            value = int(token[-2:])
        elif len(token) == 4 and token.startswith(season2):
            value = int(token[-2:])
        if value is not None and 1 <= value <= 200 and value not in candidates:
            candidates.append(value)

    return candidates[0] if len(candidates) == 1 else None


def contains_exact_season_episode_token(
    text: str,
    season: int,
    episode: int,
    localized: bool = True,
) -> bool:
    s = str(season)
    s2 = str(season).zfill(2)
    e = str(episode)
    e2 = str(episode).zfill(2)
    normalized = normalize_for_match(text)

    patterns = [
        re.compile(rf"\b{s}\s*x\s*{e2}\b", re.IGNORECASE),
        re.compile(rf"\b{s}\s*x\s*{e}\b", re.IGNORECASE),
        re.compile(rf"\bs{s2}\s*e{e2}\b", re.IGNORECASE),
        re.compile(rf"\bs{s}\s*e{e}\b", re.IGNORECASE),
    ]
    if localized:
        patterns.append(re.compile(rf"\bt{s2}\s*e{e2}\b", re.IGNORECASE))
    return any(pattern.search(normalized) for pattern in patterns)


def is_single_token_subtitle_hit(
    titles: Sequence[str],
    clean_title: str,
    parsed_year: Optional[int],
    release_year: Optional[int],
) -> bool:
    if parsed_year is None or release_year is None:
        return False
    file_tokens = match_tokens(clean_title)
    if len(file_tokens) != 1:
        return False
    token = file_tokens[0]
    if len(token) < 4:
        return False
    return any(token in match_tokens(title) for title in titles)


def evaluate_message(
    message: MessageFile,
    *,
    titles: Sequence[str],
    media_type: str,
    release_year: Optional[int],
    imdb_id: Optional[str],
    season: Optional[int],
    episode: Optional[int],
    settings: Settings,
    seen_file_ids: set[int],
    chat_title: Callable[[int], str],
    from_folder_fallback: bool = False,
    fallback_search_term: Optional[str] = None,
    fallback_chat_title_score: Optional[float] = None,
    query_term: str = "",
) -> Verdict:
    """Port of ``addToResultsIfMatch``; returns the verdict plus the numbers."""

    if message.file_id == 0:
        return Verdict(REJECTED_SIZE, "not a document/video message")
    if message.size_bytes <= 0:
        return Verdict(REJECTED_SIZE, "unknown size")
    if message.content_type == "messageDocument":
        playable, reason = is_playable_video_document(message.file_name, message.mime_type)
        if not playable:
            return Verdict(REJECTED_SIZE, reason)
    if not message.file_name.strip():
        return Verdict(REJECTED_SIZE, "blank file name")

    min_required_size = (
        MIN_FILE_SIZE_BYTES_SERIES
        if media_type.lower() == "series"
        else MIN_FILE_SIZE_BYTES_MOVIE
    )
    if message.size_bytes < min_required_size:
        return Verdict(
            REJECTED_SIZE,
            f"size={format_size(message.size_bytes)} < {format_size(min_required_size)}",
        )

    if message.file_id in seen_file_ids:
        return Verdict(DUPLICATE, "fileId already seen")
    seen_file_ids.add(message.file_id)

    match_text = build_match_text(message)
    localized_series_patterns = (
        not media_type.lower() == "series" or settings.series_i18n
    )
    parsed = parse_media_name(match_text, localized_series_patterns)

    normalized_imdb_id = normalize_imdb_id(imdb_id)
    is_imdb_only_query = (
        normalized_imdb_id is not None
        and normalize_for_match(query_term) == normalized_imdb_id
    )
    has_imdb_tag = (
        normalized_imdb_id is not None
        and normalized_imdb_id in normalize_for_match(match_text)
    )

    inferred_episode = infer_episode_from_bare_number(match_text)
    compact_season_episode = (
        infer_episode_from_compact_season_token(match_text, season)
        if from_folder_fallback and season is not None
        else None
    )
    effective_season = parsed.season if parsed.season is not None else (
        season if compact_season_episode is not None else None
    )
    effective_episode = (
        parsed.episode
        if parsed.episode is not None
        else (inferred_episode if inferred_episode is not None else compact_season_episode)
    )

    has_requested_season_token = (
        contains_requested_season_token(match_text, season, localized_series_patterns)
        or compact_season_episode is not None
    ) if season is not None else False

    has_exact_requested_token = (
        contains_exact_season_episode_token(
            match_text, season, episode, localized_series_patterns
        )
        if season is not None and episode is not None
        else False
    )

    def reject(outcome: str, detail: str) -> Verdict:
        return Verdict(
            outcome,
            detail,
            parsed=parsed,
            effective_season=effective_season,
            effective_episode=effective_episode,
        )

    # Hard override for folder-style naming (line 531 of the Kotlin file).
    if (
        from_folder_fallback
        and season is not None
        and episode is not None
        and has_exact_requested_token
        and (fallback_chat_title_score or 0.0) >= FOLDER_FALLBACK_RELAXED_CHAT_TITLE_THRESHOLD
    ):
        return Verdict(
            ACCEPTED,
            "folder-override (exact S/E token + relaxed chat title)",
            score=MATCH_THRESHOLD,
            match_score=MATCH_THRESHOLD,
            parsed=parsed,
            effective_season=effective_season,
            effective_episode=effective_episode,
        )

    if media_type.lower() == "series":
        if season is not None and effective_season is None:
            can_relax_season = (
                from_folder_fallback
                and has_requested_season_token
                and episode is not None
                and effective_episode is not None
                and effective_episode == episode
            )
            if not can_relax_season:
                return reject(REJECTED_SEASON_EPISODE, "missing-season")
        if episode is not None and effective_episode is None:
            return reject(REJECTED_SEASON_EPISODE, "missing-episode")
        if (
            season is not None
            and effective_season is not None
            and effective_season != season
        ):
            return reject(
                REJECTED_SEASON_EPISODE,
                f"season-mismatch parsed={effective_season} wanted={season}",
            )
        if (
            episode is not None
            and effective_episode is not None
            and effective_episode != episode
        ):
            return reject(
                REJECTED_SEASON_EPISODE,
                f"episode-mismatch parsed={effective_episode} wanted={episode}",
            )
    else:
        if (
            parsed.year is not None
            and release_year is not None
            and abs(parsed.year - release_year) > 1
        ):
            return reject(
                REJECTED_TITLE,
                f"year-mismatch parsed={parsed.year} wanted={release_year}",
            )
        if settings.discard_series_in_movies and (
            parsed.season is not None or parsed.episode is not None
        ):
            return reject(
                REJECTED_SERIES,
                f"series file in movie search S={parsed.season} E={parsed.episode}",
            )

    detail = best_score_detail(titles, parsed.clean_title)
    title_score = detail["score"]
    title_accepted = is_imdb_only_query or has_imdb_tag or title_score >= MATCH_THRESHOLD

    single_token_hit = (
        not title_accepted
        and media_type.lower() != "series"
        and is_single_token_subtitle_hit(
            titles, parsed.clean_title, parsed.year, release_year
        )
    )
    effective_score = max(title_score, MATCH_THRESHOLD) if single_token_hit else title_score

    channel_context_score: Optional[float] = None
    if not title_accepted and not single_token_hit:
        is_series = media_type.lower() == "series"
        has_requested_episode = season is not None or episode is not None
        has_parsed_episode_markers = (
            effective_season is not None or effective_episode is not None
        )
        can_use_channel_context = (
            settings.allow_channel_context
            and is_series
            and has_requested_episode
            and has_parsed_episode_markers
        )
        if not can_use_channel_context:
            return Verdict(
                REJECTED_TITLE,
                f"score={title_score:.3f} < {MATCH_THRESHOLD}",
                score=title_score,
                parsed=parsed,
                score_detail=detail,
                effective_season=effective_season,
                effective_episode=effective_episode,
            )

        resolved_chat_title = chat_title(message.chat_id) or ""
        channel_context_score = best_score(titles, resolved_chat_title)
        if channel_context_score < MATCH_THRESHOLD:
            return Verdict(
                REJECTED_TITLE,
                f"score={title_score:.3f} < {MATCH_THRESHOLD} and chatScore={channel_context_score:.3f} < {MATCH_THRESHOLD}",
                score=title_score,
                parsed=parsed,
                score_detail=detail,
                channel_context_score=channel_context_score,
                effective_season=effective_season,
                effective_episode=effective_episode,
            )

    if has_imdb_tag:
        match_score = max(effective_score, 0.95)
    elif is_imdb_only_query:
        match_score = max(effective_score, 0.85)
    elif channel_context_score is not None and channel_context_score > 0.0:
        match_score = max(
            effective_score,
            max(channel_context_score * 0.92, MATCH_THRESHOLD),
        )
    else:
        match_score = effective_score

    return Verdict(
        ACCEPTED,
        "channel-context" if channel_context_score is not None else (
            "single-token-subtitle" if single_token_hit else "title"
        ),
        score=effective_score,
        match_score=match_score,
        parsed=parsed,
        score_detail=detail,
        channel_context_score=channel_context_score,
        effective_season=effective_season,
        effective_episode=effective_episode,
    )


def build_match_text(message: MessageFile) -> str:
    caption = (message.caption or "").strip()
    file_name = message.file_name
    if not file_name.strip() and caption:
        return caption
    if file_name.strip() and caption:
        return f"{file_name} {caption}"
    return file_name


# ---------------------------------------------------------------------------
# Ranking (mirror languagePriorityScore / qualityRank / final sort)
# ---------------------------------------------------------------------------

def language_priority_score(file_name: str, preferred_language_code: str, region: str) -> int:
    normalized = normalize_for_match(file_name)

    def contains_any(terms: Sequence[str]) -> bool:
        return any(term in normalized for term in terms)

    has_spanish = contains_any(["castellano", "espanol", "spanish", "latino"])
    has_castilian = contains_any(["castellano", "espana", "espanol espana"])
    has_latam = contains_any(["latino", "latam"])
    has_english = contains_any(["english", "ingles"])
    is_dual = contains_any(["dual", "multi audio", "multiaudio"])

    if preferred_language_code == "es":
        if region == "latam" and has_latam:
            return 40
        if region == "latam" and has_spanish:
            return 34
        if region == "latam" and has_castilian:
            return 30
        if has_castilian:
            return 40
        if has_spanish:
            return 34
        if has_latam:
            return 30
        if is_dual and (has_spanish or has_english):
            return 26
        if is_dual:
            return 22
        if has_english:
            return 10
        return 0
    if preferred_language_code == "en":
        if has_english:
            return 40
        if is_dual and has_english:
            return 30
        if is_dual:
            return 20
        if has_spanish:
            return 8
        return 0
    if is_dual:
        return 24
    if has_english or has_spanish:
        return 16
    return 0


def quality_rank(quality: Optional[str]) -> int:
    if quality is None:
        return -1
    q = quality.lower()
    if "4k" in q or "2160" in q:
        return 2160
    if "1080" in q:
        return 1080
    if "720" in q:
        return 720
    if "480" in q:
        return 480
    if "360" in q:
        return 360
    return 0


def format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


# ---------------------------------------------------------------------------
# TDLib JSON client (ctypes; only needed by the optional ``tdlib`` backend)
# ---------------------------------------------------------------------------

class TdError(RuntimeError):
    def __init__(self, payload: dict[str, Any]):
        self.payload = payload
        super().__init__(
            f"TDLib {payload.get('message', 'error')} (code={payload.get('code')})"
        )


def find_tdjson_path(explicit: Optional[str] = None) -> str:
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    env_path = os.environ.get("TDJSON_PATH")
    if env_path:
        candidates.append(env_path)

    # ``pip install tdjson`` ships the library and exposes its path; older
    # helper packages used different names, so probe a few of them.
    for module_name in ("tdjson", "prebuilt_tdlib"):
        try:
            module = __import__(module_name)  # type: ignore
        except Exception:
            continue
        for attribute in ("get_tdjson_path", "TDJSON_PATH", "path"):
            value = getattr(module, attribute, None)
            if isinstance(value, str) and value:
                candidates.append(value)
            elif callable(value):
                try:
                    candidates.append(str(value()))
                except Exception:
                    pass

    system = platform.system()
    names = (
        ["libtdjson.dylib", "libtdjson.so", "libtdjson.so.1"]
        if system != "Windows"
        else ["tdjson.dll"]
    )
    for prefix in ("/opt/homebrew/lib", "/usr/local/lib", "/usr/lib", "/usr/lib/x86_64-linux-gnu"):
        for name in names:
            candidates.append(os.path.join(prefix, name))

    local = Path(__file__).resolve().parent / "tdjson"
    for name in names:
        candidates.append(str(local / name))

    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate

    raise SystemExit(
        "libtdjson not found, so the tdlib backend is unavailable.\n"
        "Options:\n"
        "  * python3 -m pip install tdjson   (macOS wheels are arm64-only)\n"
        "  * point TDJSON_PATH at a libtdjson you built or installed yourself\n"
        "  * use --backend telethon (pure Python, installs anywhere)"
    )


class TdJson:
    def __init__(self, library_path: str, verbosity: int = 1):
        self._lib = ctypes.CDLL(library_path)
        self._lib.td_json_client_create.restype = ctypes.c_void_p
        self._lib.td_json_client_create.argtypes = []
        self._lib.td_json_client_send.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        self._lib.td_json_client_receive.restype = ctypes.c_char_p
        self._lib.td_json_client_receive.argtypes = [ctypes.c_void_p, ctypes.c_double]
        self._lib.td_json_client_execute.restype = ctypes.c_char_p
        self._lib.td_json_client_execute.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        self._lib.td_json_client_destroy.argtypes = [ctypes.c_void_p]
        self._lib.td_set_log_verbosity_level.argtypes = [ctypes.c_int]
        self._lib.td_set_log_verbosity_level(verbosity)

        self._client = self._lib.td_json_client_create()
        self._pending: list[dict[str, Any]] = []
        self._extra = 0
        self._chat_titles: dict[int, str] = {}

    # -- low level -----------------------------------------------------
    def _send_raw(self, method: dict[str, Any]) -> None:
        payload = json.dumps(method, ensure_ascii=False).encode("utf-8")
        self._lib.td_json_client_send(self._client, payload)

    def _receive_raw(self, timeout: float) -> Optional[dict[str, Any]]:
        result = self._lib.td_json_client_receive(self._client, ctypes.c_double(timeout))
        if not result:
            return None
        return json.loads(result.decode("utf-8"))

    def poll(self, timeout: float = 1.0) -> Optional[dict[str, Any]]:
        if self._pending:
            return self._pending.pop(0)
        return self._receive_raw(timeout)

    def call(self, method: dict[str, Any], timeout: float = SEARCH_TIMEOUT_MS / 1000.0) -> dict[str, Any]:
        self._extra += 1
        method = dict(method, **{"@extra": self._extra})
        self._send_raw(method)

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"TDLib timeout for {method.get('@type')}")
            event = self._receive_raw(min(remaining, 1.0))
            if event is None:
                continue
            if event.get("@extra") == self._extra:
                if event.get("@type") == "error":
                    raise TdError(event)
                return event
            self._pending.append(event)

    def close(self) -> None:
        self._lib.td_json_client_destroy(self._client)

    # -- auth ----------------------------------------------------------
    def authorize(self, session_dir: Path, api_id: int, api_hash: str, login: str, phone: Optional[str]) -> None:
        session_dir.mkdir(parents=True, exist_ok=True)
        state = ""
        while True:
            event = self.poll(1.0)
            if event is None:
                continue
            if event.get("@type") != "updateAuthorizationState":
                continue
            state = event["authorization_state"]["@type"]

            if state == "authorizationStateWaitTdlibParameters":
                self._send_raw({
                    "@type": "setTdlibParameters",
                    "database_directory": str(session_dir),
                    "files_directory": str(session_dir / "files"),
                    "use_file_database": False,
                    "use_chat_info_database": False,
                    "use_message_database": False,
                    "use_secret_chats": False,
                    "api_id": api_id,
                    "api_hash": api_hash,
                    "system_language_code": "es",
                    "device_model": "nuvio-tg-diag",
                    "system_version": platform.platform()[:64],
                    "application_version": "1.0",
                })
            elif state == "authorizationStateWaitPhoneNumber":
                if login == "qr":
                    print("Scan the QR link with Telegram -> Settings -> Devices -> Link desktop device")
                    self._send_raw({"@type": "requestQrCodeAuthentication"})
                else:
                    number = phone or input("Phone number (+34...): ").strip()
                    self._send_raw({
                        "@type": "setAuthenticationPhoneNumber",
                        "phone_number": number,
                    })
            elif state == "authorizationStateWaitOtherDeviceConfirmation":
                link = event["authorization_state"].get("link", "")
                print(f"QR link: {link}")
            elif state == "authorizationStateWaitCode":
                if event["authorization_state"].get("code_info", {}).get("type", {}).get("@type") == "authenticationCodeTypeTelegramMessage":
                    print("Login code sent to your Telegram app.")
                code = input("Login code: ").strip()
                self._send_raw({"@type": "checkAuthenticationCode", "code": code})
            elif state == "authorizationStateWaitPassword":
                hint = event["authorization_state"].get("password_hint", "")
                if hint:
                    print(f"2FA hint: {hint}")
                password = getpass.getpass("2FA password: ")
                self._send_raw({"@type": "checkAuthenticationPassword", "password": password})
            elif state == "authorizationStateReady":
                return
            elif state == "authorizationStateClosed":
                raise SystemExit("TDLib closed the session unexpectedly")
            elif state == "authorizationStateLoggingOut":
                raise SystemExit("Session is logging out")
            else:
                print(f"[auth] waiting: {state}")

    # -- helpers -------------------------------------------------------
    def chat_title(self, chat_id: int) -> str:
        if chat_id in self._chat_titles:
            return self._chat_titles[chat_id]
        try:
            chat = self.call({"@type": "getChat", "chat_id": chat_id}, timeout=10.0)
            title = chat.get("title", "") or ""
        except (TdError, TimeoutError):
            title = ""
        self._chat_titles[chat_id] = title
        return title


def tdjson_available(explicit: Optional[str]) -> bool:
    try:
        find_tdjson_path(explicit)
        return True
    except SystemExit:
        return False


def note(message: str) -> None:
    """Progress line on stderr, so stdout stays clean for the report."""
    print(message, file=sys.stderr, flush=True)


def parse_proxy(url: str) -> dict[str, Any]:
    """Turn ``socks5://user:pass@host:port`` into Telethon's proxy dict."""
    if "://" not in url:
        url = f"socks5://{url}"
    parsed = urlparse(url)
    kinds = {
        "socks5": "socks5",
        "socks5h": "socks5",
        "socks4": "socks4",
        "http": "http",
        "https": "http",
    }
    kind = kinds.get(parsed.scheme)
    if kind is None or not parsed.hostname:
        raise SystemExit(
            f"Unsupported proxy {url!r}. Use socks5://host:port or http://host:port"
        )
    config: dict[str, Any] = {
        "proxy_type": kind,
        "addr": parsed.hostname,
        "port": parsed.port or (1080 if kind == "socks5" else 8080),
        "rdns": True,
    }
    if parsed.username:
        config["username"] = parsed.username
    if parsed.password:
        config["password"] = parsed.password
    return config


def check_reachability() -> None:
    """Report whether a Telegram DC answers TCP/443, so a silent hang is clear."""
    endpoints = (("149.154.167.51", 443), ("149.154.175.53", 443))
    for host, port in endpoints:
        started = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=6.0):
                note(f"[i] Telegram DC {host}:{port} reachable "
                     f"({(time.monotonic() - started) * 1000:.0f} ms)")
                return
        except OSError as error:
            note(f"[!] cannot reach {host}:{port} ({error})")
    note(
        "[!] no Telegram DC answered. The network is blocking MTProto (common on "
        "some ISPs/guest networks): retry with --proxy socks5://host:port, or run "
        "the script from another network."
    )


def open_backend(args: argparse.Namespace) -> SearchBackend:
    api_id = args.api_id or os.environ.get("TG_API_ID")
    api_hash = args.api_hash or os.environ.get("TG_API_HASH")
    if not api_id or not api_hash:
        raise SystemExit(
            "Missing Telegram API credentials. Export TG_API_ID and TG_API_HASH "
            "(create them at https://my.telegram.org) or pass --api-id/--api-hash."
        )
    if not str(api_id).isdigit():
        raise SystemExit(f"TG_API_ID must be numeric, got {api_id!r}")

    requested = getattr(args, "backend", "auto")
    if requested == "auto":
        requested = "tdlib" if tdjson_available(args.tdjson) else "telethon"

    session_dir = session_path(args.session)

    if requested == "tdlib":
        client = TdJson(find_tdjson_path(args.tdjson), verbosity=args.td_verbosity)
        client.authorize(session_dir, int(api_id), str(api_hash), args.login, args.phone)
        return TdlibBackend(client)

    return TelethonBackend(
        session_dir,
        int(api_id),
        str(api_hash),
        args.login,
        getattr(args, "phone", None),
        proxy=getattr(args, "proxy", None),
    )


def session_path(name: str) -> Path:
    root = os.environ.get("NUVIO_TG_DIAG_HOME")
    base = Path(root).expanduser() if root else Path.home() / ".cache" / "nuvio-tg-diag"
    return base / name


# ---------------------------------------------------------------------------
# Message extraction from TDLib JSON
# ---------------------------------------------------------------------------

def message_from_json(message: dict[str, Any]) -> Optional[MessageFile]:
    content = message.get("content") or {}
    content_type = content.get("@type", "")
    chat_id = int(message.get("chat_id", 0))
    message_id = int(message.get("id", 0))
    date = message.get("date")

    if content_type == "messageDocument":
        document = content.get("document") or {}
        document_file = document.get("document") or {}
        file_id = int(document_file.get("id", 0))
        size = int(document_file.get("size") or document_file.get("expected_size") or 0)
        caption = ((content.get("caption") or {}).get("text") or "").strip()
        return MessageFile(
            chat_id=chat_id,
            message_id=message_id,
            file_id=file_id,
            file_name=document.get("file_name") or "",
            size_bytes=size,
            mime_type=document.get("mime_type"),
            caption=caption,
            content_type=content_type,
            date=date,
        )

    if content_type == "messageVideo":
        video = content.get("video") or {}
        video_file = video.get("video") or {}
        file_id = int(video_file.get("id", 0))
        size = int(video_file.get("size") or video_file.get("expected_size") or 0)
        caption = ((content.get("caption") or {}).get("text") or "").strip()
        return MessageFile(
            chat_id=chat_id,
            message_id=message_id,
            file_id=file_id,
            file_name=video.get("file_name") or "",
            size_bytes=size,
            mime_type=video.get("mime_type"),
            caption=caption,
            content_type=content_type,
            date=date,
        )

    return None


# ---------------------------------------------------------------------------
# Search run
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Backends: TDLib (exact same calls as the app) or Telethon (pure Python)
# ---------------------------------------------------------------------------

FILTER_DOCUMENT = "searchMessagesFilterDocument"
FILTER_VIDEO = "searchMessagesFilterVideo"
FILTERS = (FILTER_DOCUMENT, FILTER_VIDEO)


class SearchBackend:
    """Minimal interface the search pipeline needs; both backends are sync."""

    name = "base"

    def search_global(self, query: str, filter_name: str, limit: int) -> list[MessageFile]:
        raise NotImplementedError

    def search_chat(self, chat_id: int, query: str, filter_name: str, limit: int) -> list[MessageFile]:
        raise NotImplementedError

    def chat_history(self, chat_id: int, limit: int, from_message_id: int = 0) -> list[MessageFile]:
        raise NotImplementedError

    def search_chats(self, query: str, limit: int) -> list[int]:
        raise NotImplementedError

    def chat_title(self, chat_id: int) -> str:
        raise NotImplementedError

    def describe(self) -> str:
        return self.name

    def close(self) -> None:
        pass


class TdlibBackend(SearchBackend):
    """TDLib JSON calls, identical to ``TelegramClientManager.sendRequest``."""

    name = "tdlib"

    def __init__(self, client: "TdJson"):
        self._client = client

    def search_global(self, query: str, filter_name: str, limit: int) -> list[MessageFile]:
        result = self._client.call({
            "@type": "searchMessages",
            "chat_id": 0,
            "query": query,
            "offset": "",
            "limit": limit,
            "filter": {"@type": filter_name},
        })
        return self._convert(result.get("messages") or [])

    def search_chat(self, chat_id: int, query: str, filter_name: str, limit: int) -> list[MessageFile]:
        result = self._client.call({
            "@type": "searchChatMessages",
            "chat_id": chat_id,
            "query": query,
            "sender_id": None,
            "from_message_id": 0,
            "offset": 0,
            "limit": limit,
            "filter": {"@type": filter_name},
        })
        return self._convert(result.get("messages") or [])

    def chat_history(self, chat_id: int, limit: int, from_message_id: int = 0) -> list[MessageFile]:
        result = self._client.call({
            "@type": "getChatHistory",
            "chat_id": chat_id,
            "from_message_id": from_message_id,
            "offset": 0,
            "limit": limit,
            "only_local": False,
        })
        return self._convert(result.get("messages") or [])

    def search_chats(self, query: str, limit: int) -> list[int]:
        found = self._client.call(
            {"@type": "searchChats", "query": query, "limit": limit}, timeout=8.0
        )
        return [int(chat_id) for chat_id in (found.get("chat_ids") or [])]

    def chat_title(self, chat_id: int) -> str:
        return self._client.chat_title(chat_id)

    def describe(self) -> str:
        try:
            me = self._client.call({"@type": "getMe"}, timeout=15.0)
        except (TdError, TimeoutError):
            return "tdlib (authorized)"
        return (
            f"tdlib as {me.get('first_name', '')} {me.get('last_name', '')} "
            f"id={me.get('id')}"
        )

    def close(self) -> None:
        self._client.close()

    @staticmethod
    def _convert(messages: Sequence[dict[str, Any]]) -> list[MessageFile]:
        converted: list[MessageFile] = []
        for message in messages:
            info = message_from_json(message)
            if info is None:
                content = message.get("content") or {}
                info = MessageFile(
                    chat_id=int(message.get("chat_id", 0)),
                    message_id=int(message.get("id", 0)),
                    file_id=0,
                    file_name="",
                    size_bytes=0,
                    content_type=content.get("@type", ""),
                    date=message.get("date"),
                )
            converted.append(info)
        return converted


class TelethonBackend(SearchBackend):
    """Pure-Python MTProto via Telethon.

    Used when no ``libtdjson`` is available (Intel macOS, for instance).
    ``messages.searchGlobal``/``messages.search``/``messages.getHistory`` are
    the MTProto methods TDLib itself calls, so the server-side result set is the
    same; only the local plumbing differs.
    """

    name = "telethon"

    def __init__(
        self,
        session_dir: Path,
        api_id: int,
        api_hash: str,
        login: str,
        phone: Optional[str],
        proxy: Optional[str] = None,
    ):
        try:
            from telethon import TelegramClient, functions, types, utils
            from telethon.errors import SessionPasswordNeededError
            from telethon.tl.types import DocumentAttributeVideo
        except ImportError as error:  # pragma: no cover - depends on the machine
            raise SystemExit(
                "Telethon is not installed. Run:\n"
                "  python3 -m pip install --user telethon\n"
                "or use --backend tdlib with a libtdjson available."
            ) from error

        self._TelegramClient = TelegramClient
        self._functions = functions
        self._types = types
        self._utils = utils
        self._SessionPasswordNeededError = SessionPasswordNeededError
        self._video_attribute = DocumentAttributeVideo

        self._entities: dict[int, Any] = {}
        self._titles: dict[int, str] = {}

        session_dir.mkdir(parents=True, exist_ok=True)
        # One loop, driven by this thread. The client has to be *constructed*
        # while that loop is running: Telethon binds its internal events and
        # queues to the loop that is current at construction time, and a client
        # built on another loop than the one running its tasks deadlocks with
        # "Future attached to a different loop".
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._proxy = proxy
        self._client: Any = None

        note(f"[i] backend telethon, api_id={api_id}, session={session_dir}")
        if proxy:
            note(f"[i] using proxy {proxy}")
        else:
            check_reachability()
        note("[i] connecting to Telegram...")
        try:
            self._run(self._connect(session_dir, api_id, api_hash), timeout=90)
            authorized = self._run(self._client.is_user_authorized(), timeout=30)
        except Exception as error:  # bad api_id/hash, no network, ...
            raise SystemExit(f"Telethon could not connect: {error}") from error
        note("[i] connected")

        if authorized:
            note("[i] existing session reused (already authorized)")
        else:
            note("[i] no session yet: starting the login flow")
            try:
                self._authorize(login, phone)
            except Exception as error:
                raise SystemExit(f"Telethon login failed: {error}") from error

    async def _connect(self, session_dir: Path, api_id: int, api_hash: str) -> None:
        self._client = self._TelegramClient(
            str(session_dir / "session"),
            api_id,
            api_hash,
            loop=self._loop,
            device_model="nuvio-tg-diag",
            app_version="1.0",
            flood_sleep_threshold=120,
            timeout=15,
            connection_retries=3,
            retry_delay=1,
            request_retries=3,
            proxy=parse_proxy(self._proxy) if self._proxy else None,
        )
        await self._client.connect()

    # -- plumbing ------------------------------------------------------
    def _run(self, coroutine: Any, timeout: float = 120.0) -> Any:
        try:
            if timeout:
                return self._loop.run_until_complete(
                    asyncio.wait_for(coroutine, timeout=timeout)
                )
            return self._loop.run_until_complete(coroutine)
        except asyncio.TimeoutError as error:
            raise TimeoutError(f"Telethon call timed out after {timeout:.0f}s") from error

    @staticmethod
    def _print_qr(url: str) -> None:
        """Print an ASCII QR when ``qrcode`` is installed, else the raw link."""
        print(f"QR link: {url}")
        try:
            import qrcode  # optional dependency
        except ImportError:
            print(
                "  (install `qrcode` to see the QR here, or open the link above on the "
                "phone: Telegram -> Settings -> Devices -> Link desktop device)"
            )
            return
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)

    def _authorize(self, login: str, phone: Optional[str]) -> None:
        if login == "qr":
            print("Scan the QR with Telegram -> Settings -> Devices -> Link desktop device")
            while True:
                qr = self._run(self._client.qr_login())
                self._print_qr(qr.url)
                try:
                    self._run(qr.wait(60))
                    return
                except self._SessionPasswordNeededError:
                    password = getpass.getpass("2FA password: ")
                    self._run(self._client.sign_in(password=password))
                    return
                except (asyncio.TimeoutError, TimeoutError):
                    try:
                        self._run(qr.recreate())
                    except Exception:
                        pass
                    continue

        number = (phone or input("Phone number (+34...): ")).strip().replace(" ", "")
        if not number.startswith("+"):
            raise SystemExit("The phone number must be in international format, e.g. +34600111222")
        self._run(self._client.send_code_request(number))
        code = input("Login code: ").strip()
        try:
            self._run(self._client.sign_in(number, code))
        except self._SessionPasswordNeededError:
            password = getpass.getpass("2FA password: ")
            self._run(self._client.sign_in(password=password))

    def _entity(self, chat_id: int) -> Any:
        entity = self._entities.get(chat_id)
        if entity is not None:
            return entity
        try:
            entity = self._run(self._client.get_entity(chat_id), timeout=20.0)
        except Exception:
            return None
        self._entities[chat_id] = entity
        return entity

    def _filter(self, filter_name: str) -> Any:
        if filter_name == FILTER_VIDEO:
            return self._types.InputMessagesFilterVideo()
        return self._types.InputMessagesFilterDocument()

    @staticmethod
    def _title_of(entity: Any) -> str:
        if entity is None:
            return ""
        title = getattr(entity, "title", None)
        if title:
            return str(title)
        parts = [
            getattr(entity, "first_name", None) or "",
            getattr(entity, "last_name", None) or "",
        ]
        name = " ".join(part for part in parts if part).strip()
        if name:
            return name
        return str(getattr(entity, "username", "") or "")

    def _convert(self, messages: Sequence[Any]) -> list[MessageFile]:
        converted: list[MessageFile] = []
        for message in messages:
            document = getattr(message, "document", None) or getattr(message, "video", None)
            if document is None:
                continue
            file_name = ""
            has_video = False
            for attribute in getattr(document, "attributes", None) or []:
                if isinstance(attribute, self._types.DocumentAttributeFilename):
                    file_name = attribute.file_name
                elif isinstance(attribute, self._video_attribute):
                    has_video = True

            chat_id = getattr(message, "chat_id", None)
            if chat_id is None:
                try:
                    chat_id = self._utils.get_peer_id(message.peer_id)
                except Exception:
                    chat_id = 0
            chat_id = int(chat_id or 0)
            entity = getattr(message, "chat", None)
            if entity is not None and chat_id:
                self._entities.setdefault(chat_id, entity)

            converted.append(
                MessageFile(
                    chat_id=chat_id,
                    message_id=int(getattr(message, "id", 0) or 0),
                    file_id=int(getattr(document, "id", 0) or 0),
                    file_name=file_name or "",
                    size_bytes=int(getattr(document, "size", 0) or 0),
                    mime_type=getattr(document, "mime_type", None),
                    caption=(getattr(message, "message", "") or "").strip(),
                    content_type="messageVideo" if has_video else "messageDocument",
                    date=int(message.date.timestamp()) if getattr(message, "date", None) else None,
                )
            )
        return converted

    # -- interface -----------------------------------------------------
    def search_global(self, query: str, filter_name: str, limit: int) -> list[MessageFile]:
        request = self._functions.messages.SearchGlobalRequest(
            q=query,
            filter=self._filter(filter_name),
            min_date=None,
            max_date=None,
            offset_rate=0,
            offset_peer=self._types.InputPeerEmpty(),
            offset_id=0,
            limit=limit,
        )
        result = self._run(self._client(request), timeout=60.0)
        return self._convert(getattr(result, "messages", []) or [])

    def search_chat(self, chat_id: int, query: str, filter_name: str, limit: int) -> list[MessageFile]:
        entity = self._entity(chat_id)
        if entity is None:
            return []
        request = self._functions.messages.SearchRequest(
            peer=entity,
            q=query,
            filter=self._filter(filter_name),
            min_date=None,
            max_date=None,
            offset_id=0,
            add_offset=0,
            limit=limit,
            max_id=0,
            min_id=0,
            hash=0,
        )
        result = self._run(self._client(request), timeout=60.0)
        return self._convert(getattr(result, "messages", []) or [])

    def chat_history(self, chat_id: int, limit: int, from_message_id: int = 0) -> list[MessageFile]:
        entity = self._entity(chat_id)
        if entity is None:
            return []
        request = self._functions.messages.GetHistoryRequest(
            peer=entity,
            offset_id=from_message_id,
            offset_date=None,
            add_offset=0,
            limit=limit,
            max_id=0,
            min_id=0,
            hash=0,
        )
        result = self._run(self._client(request), timeout=60.0)
        return self._convert(getattr(result, "messages", []) or [])

    def search_chats(self, query: str, limit: int) -> list[int]:
        request = self._functions.contacts.SearchRequest(q=query, limit=limit)
        result = self._run(self._client(request), timeout=30.0)
        chat_ids: list[int] = []
        for chat in getattr(result, "chats", []) or []:
            marked = int(self._utils.get_peer_id(chat))
            self._entities[marked] = chat
            self._titles[marked] = self._title_of(chat)
            chat_ids.append(marked)
        return chat_ids

    def chat_title(self, chat_id: int) -> str:
        if chat_id in self._titles:
            return self._titles[chat_id]
        title = self._title_of(self._entity(chat_id))
        self._titles[chat_id] = title
        return title

    def describe(self) -> str:
        try:
            me = self._run(self._client.get_me(), timeout=20.0)
        except Exception:
            return "telethon (authorized)"
        if me is None:
            return "telethon (authorized)"
        name = " ".join(part for part in (me.first_name, me.last_name) if part)
        return f"telethon as {name} @{me.username} id={me.id}"

    def close(self) -> None:
        if self._client is not None:
            # ``TelegramClient.disconnect`` returns a Future instead of being a
            # coroutine when a loop is already running, so use the coroutine.
            closer = getattr(self._client, "_disconnect_coro", None)
            if closer is not None:
                try:
                    self._run(closer(), timeout=15.0)
                except BaseException:
                    pass

        async def _shutdown() -> None:
            current = asyncio.current_task()
            pending = [task for task in asyncio.all_tasks() if task is not current]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=5.0)

        # No ``wait_for`` here: it would wrap the coroutine in a second task and
        # the shutdown would end up cancelling its own parent.
        try:
            self._run(_shutdown(), timeout=0)
        except BaseException:
            pass
        try:
            self._loop.close()
        except BaseException:
            pass

@dataclass
class Row:
    phase: str
    query: str
    filter_name: str
    chat_id: int
    chat_title: str
    message_id: int
    file_id: int
    file_name: str
    size_bytes: int
    caption: str
    verdict: Verdict
    within_app_limit: bool


@dataclass
class SearchReport:
    titles: list[str]
    candidate_titles: list[str]
    queries: list[str]
    rows: list[Row] = field(default_factory=list)
    accepted: list[Row] = field(default_factory=list)
    counters: dict[str, int] = field(default_factory=dict)
    folder_stats: dict[str, Any] = field(default_factory=dict)
    truncated_at_app_limit: bool = False
    scanned_all: bool = False


def run_search(backend: SearchBackend, args: argparse.Namespace) -> SearchReport:
    titles = [title for title in (args.title + args.alt) if title.strip()]
    if not titles:
        raise SystemExit("Need at least one --title")

    media_type = args.type.lower()
    if media_type not in ("series", "movie"):
        raise SystemExit("--type must be series or movie")

    candidate_titles = build_candidate_titles(titles)
    if not candidate_titles:
        raise SystemExit("No candidate titles after expansion")

    settings = Settings(
        series_i18n=not args.no_series_i18n,
        discard_series_in_movies=not args.no_discard_series_in_movies,
        allow_channel_context=not args.no_channel_context,
    )

    localized = (media_type != "series") or settings.series_i18n
    queries = build_search_queries(
        candidate_titles, args.imdb, args.season, args.episode, localized
    )

    report = SearchReport(titles=titles, candidate_titles=candidate_titles, queries=queries)
    seen_file_ids: set[int] = set()
    report.scanned_all = args.scan_all
    max_results = None if args.scan_all or args.max_results == 0 else args.max_results
    counters = {
        ACCEPTED: 0,
        DUPLICATE: 0,
        REJECTED_SIZE: 0,
        REJECTED_TITLE: 0,
        REJECTED_SEASON_EPISODE: 0,
        REJECTED_SERIES: 0,
    }
    fallback_seed_chat_ids: list[int] = []

    def consider(
        info: MessageFile,
        *,
        phase: str,
        query: str,
        filter_name: str,
        from_folder_fallback: bool = False,
        fallback_search_term: Optional[str] = None,
        fallback_chat_title_score: Optional[float] = None,
    ) -> Row:
        verdict = evaluate_message(
            info,
            titles=titles,
            media_type=media_type,
            release_year=args.year,
            imdb_id=args.imdb,
            season=args.season,
            episode=args.episode,
            settings=settings,
            seen_file_ids=seen_file_ids,
            chat_title=backend.chat_title,
            from_folder_fallback=from_folder_fallback,
            fallback_search_term=fallback_search_term,
            fallback_chat_title_score=fallback_chat_title_score,
            query_term=query,
        )

        counters[verdict.outcome] += 1
        if verdict.outcome == REJECTED_SEASON_EPISODE and len(fallback_seed_chat_ids) < FOLDER_FALLBACK_CHAT_SEARCH_LIMIT:
            if info.chat_id and info.chat_id not in fallback_seed_chat_ids:
                fallback_seed_chat_ids.append(info.chat_id)

        within_limit = max_results is None or len(report.accepted) < max_results
        row = Row(
            phase=phase,
            query=query,
            filter_name=filter_name,
            chat_id=info.chat_id,
            chat_title=backend.chat_title(info.chat_id) if info.chat_id else "",
            message_id=info.message_id,
            file_id=info.file_id,
            file_name=info.file_name,
            size_bytes=info.size_bytes,
            caption=info.caption,
            verdict=verdict,
            within_app_limit=within_limit,
        )
        report.rows.append(row)
        if verdict.outcome == ACCEPTED and within_limit:
            report.accepted.append(row)
        return row

    # -- phase 1: global search, exactly like searchStreams -----------------
    stop = False
    for query in queries:
        if stop:
            break
        for filter_name in FILTERS:
            if stop:
                break
            for info in backend.search_global(query, filter_name, args.search_limit):
                if max_results is not None and len(report.accepted) >= max_results:
                    report.truncated_at_app_limit = True
                    stop = True
                    break
                consider(info, phase="search", query=query, filter_name=filter_name)

    # -- phase 2: folder fallback (series with S/E, only when nothing found) -
    folder_enabled = args.folder_fallback
    forced = getattr(args, "force_fallback", False)
    if (
        folder_enabled
        and (forced or not report.accepted)
        and settings.allow_channel_context
        and media_type == "series"
        and (args.season is not None or args.episode is not None)
    ):
        if forced and report.accepted:
            print("\n[!] folder fallback forced with results already accepted "
                  "(diagnostic only; the app skips it in this case)\n",
                  file=sys.stderr, flush=True)
        report.folder_stats = run_folder_fallback(
            backend=backend,
            report=report,
            titles=candidate_titles,
            media_type=media_type,
            args=args,
            settings=settings,
            seen_file_ids=seen_file_ids,
            fallback_seed_chat_ids=fallback_seed_chat_ids,
            consider=consider,
            counters=counters,
            max_results=max_results,
        )

    report.counters = counters
    return report


def run_folder_fallback(
    *,
    backend: SearchBackend,
    report: SearchReport,
    titles: Sequence[str],
    media_type: str,
    args: argparse.Namespace,
    settings: Settings,
    seen_file_ids: set[int],
    fallback_seed_chat_ids: Sequence[int],
    consider: Callable[..., Row],
    counters: dict[str, int],
    max_results: Optional[int],
) -> dict[str, Any]:
    chat_ids: "OrderedDict[int, None]" = OrderedDict()
    for chat_id in fallback_seed_chat_ids:
        if chat_id:
            chat_ids[chat_id] = None

    search_titles = []
    for title in titles:
        for variant in (title, normalize_for_match(title)):
            variant = variant.strip()
            if len(variant) >= 3 and variant not in search_titles:
                search_titles.append(variant)
    search_titles = search_titles[:6]

    for query in search_titles:
        if len(chat_ids) >= FOLDER_FALLBACK_CHAT_SEARCH_LIMIT:
            break
        try:
            found_ids = backend.search_chats(query, FOLDER_FALLBACK_CHAT_SEARCH_LIMIT)
        except Exception:
            continue
        for chat_id in found_ids:
            if len(chat_ids) < FOLDER_FALLBACK_CHAT_SEARCH_LIMIT:
                chat_ids[chat_id] = None

    scored = []
    for chat_id in chat_ids:
        title = backend.chat_title(chat_id)
        if not title.strip():
            continue
        scored.append((chat_id, best_score(titles, title)))
    scored.sort(key=lambda item: item[1], reverse=True)

    strict = [item for item in scored if item[1] >= FOLDER_FALLBACK_CHAT_TITLE_THRESHOLD]
    primary = strict or [
        item for item in scored if item[1] >= FOLDER_FALLBACK_CHAT_TITLE_THRESHOLD - 0.14
    ]
    if not primary:
        return {"chats_scanned": 0, "candidates": len(scored), "reason": "no chat title above threshold"}

    stats = {"chats_scanned": 0, "candidates": len(scored), "strict": len(strict)}
    localized = (media_type != "series") or settings.series_i18n
    episode_terms = build_episode_terms(args.season, args.episode, localized)
    search_terms = build_chat_episode_search_terms(
        args.season, args.episode, episode_terms, localized
    )

    def scan(chats: Sequence[tuple[int, float]]) -> None:
        for chat_id, chat_score in chats:
            if max_results is not None and len(report.accepted) >= max_results:
                return
            stats["chats_scanned"] += 1
            chat_query_term = backend.chat_title(chat_id)
            for term in search_terms:
                if max_results is not None and len(report.accepted) >= max_results:
                    return
                for filter_name in FILTERS:
                    if max_results is not None and len(report.accepted) >= max_results:
                        return
                    try:
                        messages = backend.search_chat(
                            chat_id, term, filter_name, FOLDER_FALLBACK_CHAT_QUERY_LIMIT
                        )
                    except Exception:
                        continue
                    for message in messages:
                        consider(
                            message,
                            phase="folder-search",
                            query=term,
                            filter_name=filter_name,
                            from_folder_fallback=True,
                            fallback_search_term=term,
                            fallback_chat_title_score=chat_score,
                        )

            # History sweep: catches files whose caption has no series name.
            from_message_id = 0
            for _ in range(FOLDER_FALLBACK_HISTORY_PAGES):
                if max_results is not None and len(report.accepted) >= max_results:
                    return
                try:
                    messages = backend.chat_history(
                        chat_id, FOLDER_FALLBACK_HISTORY_PAGE_SIZE, from_message_id
                    )
                except Exception:
                    return
                if not messages:
                    return
                for message in messages:
                    if max_results is not None and len(report.accepted) >= max_results:
                        return
                    consider(
                        message,
                        phase="folder-history",
                        query=chat_query_term,
                        filter_name="history",
                        from_folder_fallback=True,
                        fallback_search_term=chat_query_term,
                        fallback_chat_title_score=chat_score,
                    )
                from_message_id = messages[-1].message_id
                if from_message_id == 0:
                    return

    scan(primary)

    if not report.accepted:
        scanned_ids = {chat_id for chat_id, _ in primary}
        retry = [
            item
            for item in scored
            if item[1] >= FOLDER_FALLBACK_RELAXED_CHAT_TITLE_THRESHOLD and item[0] not in scanned_ids
        ][:FOLDER_FALLBACK_CHAT_SEARCH_LIMIT]
        if retry:
            scan(retry)

    return stats


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def print_queries(report: SearchReport, args: argparse.Namespace) -> None:
    print(f"titles           : {report.titles}")
    print(f"candidate titles : {len(report.candidate_titles)}")
    for index, title in enumerate(report.candidate_titles):
        print(f"  [{index:2d}] {title}")
    print(f"queries          : {len(report.queries)}")
    for index, query in enumerate(report.queries):
        print(f"  [{index:2d}] {query!r}")
    print()
    print("reminder: the server matches the caption, the document file name and the")
    print("          chat title (when the query is the title); the local parser,")
    print("          score and S/E gates decide what survives.")


def print_report(report: SearchReport, args: argparse.Namespace) -> None:
    print()
    print("=" * 100)
    print("ACCEPTED (what the app would list, in the app's order)")
    print("=" * 100)
    if not report.accepted:
        print("  (none)")
    else:
        ordered = sorted(
            report.accepted,
            key=lambda row: (
                -row.verdict.match_score,
                -language_priority_score(row.file_name, args.ui_lang, args.region),
                -quality_rank(row.verdict.parsed.quality if row.verdict.parsed else None),
                -row.size_bytes,
            ),
        )
        for index, row in enumerate(ordered, start=1):
            parsed = row.verdict.parsed
            print(
                f"  {index:2d}. {row.verdict.match_score:.3f} "
                f"(title {row.verdict.score:.3f}{', ctx ' + format(row.verdict.channel_context_score, '.3f') if row.verdict.channel_context_score else ''}) "
                f"S={parsed.season if parsed and parsed.season is not None else '-'}"
                f"E={parsed.episode if parsed and parsed.episode is not None else '-'} "
                f"{format_size(row.size_bytes):>9}  {row.chat_title or row.chat_id}"
            )
            print(f"      file: {row.file_name}")
            if parsed:
                print(
                    f"      clean: {parsed.clean_title!r} year={parsed.year or '-'} "
                    f"quality={parsed.quality or '-'} via {row.phase}"
                )

    print()
    print("=" * 100)
    print("REJECTED / DUPLICATED (what the app drops, and why)")
    print("=" * 100)
    rejected = [row for row in report.rows if row.verdict.outcome != ACCEPTED]
    if not rejected:
        print("  (none)")
    else:
        for row in rejected:
            parsed = row.verdict.parsed
            score = f"{row.verdict.score:.3f}" if row.verdict.score else "-"
            print(
                f"  {row.verdict.outcome:<24} score={score:>5} "
                f"{format_size(row.size_bytes):>9}  {row.chat_title or row.chat_id}"
            )
            print(f"      {row.verdict.detail}")
            print(f"      file: {row.file_name}")
            if parsed:
                print(
                    f"      clean: {parsed.clean_title!r} S={parsed.season or '-'} "
                    f"E={parsed.episode or '-'} year={parsed.year or '-'} q={parsed.quality or '-'}"
                )

    print()
    print("=" * 100)
    print("SUMMARY")
    print("=" * 100)
    total = len(report.rows)
    print(f"  messages seen        : {total}  (accepted {len(report.accepted)})")
    for outcome in (
        ACCEPTED,
        REJECTED_SIZE,
        REJECTED_TITLE,
        REJECTED_SEASON_EPISODE,
        REJECTED_SERIES,
        DUPLICATE,
    ):
        print(f"  {outcome:<21}: {report.counters.get(outcome, 0)}")
    if report.truncated_at_app_limit:
        print(f"  NOTE: stopped at MAX_RESULTS={args.max_results}; rerun with --scan-all to see the rest.")
    if report.folder_stats:
        print(f"  folder fallback      : {report.folder_stats}")

    print()
    print("=" * 100)
    print("DIAGNOSIS HINTS")
    print("=" * 100)
    hints: list[str] = []

    if not report.rows:
        hints.append(
            "No message matched any query server-side. The release is either not in "
            "a chat this account can search, or neither its caption nor its file "
            "name contains the title. Nothing in the app's parser or scorer can fix that."
        )

    if report.counters.get(ACCEPTED, 0) and report.counters.get(REJECTED_TITLE, 0) > report.counters.get(ACCEPTED, 0):
        hints.append(
            f"{report.counters.get(REJECTED_TITLE)} messages were seen but failed the title "
            "score: inspect the 'clean' strings above; the file naming may not contain the "
            "series name at all."
        )

    for row in report.accepted:
        detail = row.verdict.score_detail or {}
        extra = detail.get("bytes_extra") or []
        if extra and row.verdict.score < 0.90 and row.verdict.detail == "title":
            hints.append(
                f"DERIVED TITLE? {row.file_name!r} is accepted at {row.verdict.score:.3f} "
                f"with extra tokens {extra} (threshold 0.70). This is how spin-offs "
                "('El Desafio', 'Dead City', 'The Challenge') leak into the results."
            )

    if report.counters.get(REJECTED_SEASON_EPISODE, 0) >= 3 and not report.accepted:
        hints.append(
            f"{report.counters.get(REJECTED_SEASON_EPISODE, 0)} files were rejected on the "
            "season/episode gate: check the requested S/E against the parsed values above."
        )

    blank_named = [
        row for row in report.rows
        if row.verdict.detail == "blank file name" and row.caption.strip()
    ]
    if blank_named:
        hints.append(
            f"{len(blank_named)} messages have no DocumentAttributeFilename but do have a "
            f"caption (e.g. {blank_named[0].caption[:60]!r}). The app drops them before "
            "parsing although buildMatchText already falls back to the caption: "
            "rescue candidate, the caption carries the name."
        )

    odd_separator = [row for row in report.rows if SEASON_WITH_MULTIPLICATION_SIGN.search(f"{row.file_name} {row.caption}")]
    if odd_separator:
        hints.append(
            f"{len(odd_separator)} messages write the season/episode with '×' (U+00D7, e.g. "
            f"{odd_separator[0].caption or odd_separator[0].file_name!r}) instead of 'x'. "
            "The parser only accepts [xX], so '1×1' yields no season/episode and the "
            "message dies at the S/E gate even if the name is fine."
        )

    if report.folder_stats and not report.accepted:
        hints.append(
            "Folder fallback ran and still found nothing: the chat title did not match "
            "or its history does not contain the episode."
        )

    if not hints:
        hints.append("No obvious anomaly: the accepted set looks consistent with the thresholds.")
    for hint in hints:
        print(f"  - {hint}")


def write_jsonl(report: SearchReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in report.rows:
            parsed = row.verdict.parsed
            record = {
                "phase": row.phase,
                "query": row.query,
                "filter": row.filter_name,
                "chat_id": row.chat_id,
                "chat_title": row.chat_title,
                "message_id": row.message_id,
                "file_id": row.file_id,
                "file_name": row.file_name,
                "size_bytes": row.size_bytes,
                "caption": row.caption,
                "outcome": row.verdict.outcome,
                "detail": row.verdict.detail,
                "score": row.verdict.score,
                "match_score": row.verdict.match_score,
                "channel_context_score": row.verdict.channel_context_score,
                "within_app_limit": row.within_app_limit,
                "parsed": None if parsed is None else {
                    "clean_title": parsed.clean_title,
                    "season": parsed.season,
                    "episode": parsed.episode,
                    "quality": parsed.quality,
                    "year": parsed.year,
                },
                "score_detail": row.verdict.score_detail,
                "effective_season": row.verdict.effective_season,
                "effective_episode": row.verdict.effective_episode,
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"\nJSONL written to {path}")


# ---------------------------------------------------------------------------
# Offline commands
# ---------------------------------------------------------------------------

PARITY_VECTORS: list[tuple[str, str]] = [
    # (expected title, candidate clean title)
    ("La Casa de Papel", "La Casa de Papel"),
    ("El laberinto del fauno", "el laberinto del fauno 1080p"),
    ("Dune", "Dune Parte Dos"),
    ("El Señor de los Anillos", "El Señor de los Anillos La Comunidad del Anillo Extendida"),
    ("Coco", "Mujeres al borde de un ataque de nervios"),
    ("Money Heist", "La Casa de Papel"),
    ("El diablo viste de Prada 2", "El diablo viste de Prada 2"),
    ("El juego del calamar", "El Juego Del Calamar"),
    ("El juego del calamar", "El Juego Del Calamar El Desafio"),
    ("El juego del calamar", "El Juego del Calamar El Desafio"),
    ("Squid Game", "Squid Game The Challenge"),
    ("The Walking Dead", "The Walking Dead Dead City"),
    ("The Walking Dead", "The Walking Dead Daryl Dixon"),
    ("El juego del calamar", "Capítulo 1"),
    ("", "algo"),
    ("algo", ""),
]


def cmd_selftest(args: argparse.Namespace) -> int:
    failures = 0
    print(f"{'score':>6}  expected -> candidate")
    for expected, candidate in PARITY_VECTORS:
        value = score(expected, candidate)
        print(f"{value:6.3f}  {expected!r} -> {candidate!r}")

    print()
    checks: list[tuple[str, bool, str]] = [
        ("exact title scores ~1", score("La Casa de Papel", "La Casa de Papel") >= 0.99, ""),
        ("diacritics ignored", score("El laberinto del fauno", "el laberinto del fauno 1080p") >= 0.9, ""),
        ("Dune vs Dune Parte Dos in range", 0.55 <= score("Dune", "Dune Parte Dos") <= 1.0, ""),
        ("saga subentry penalized", score("El Señor de los Anillos", "El Señor de los Anillos La Comunidad del Anillo Extendida") < 0.75, ""),
        ("unrelated low", score("Coco", "Mujeres al borde de un ataque de nervios") < 0.4, ""),
        ("empty inputs zero", score("", "algo") == 0.0 and score("algo", "") == 0.0, ""),
        ("sequel file kept", score("El diablo viste de Prada 2", parse_media_name("z El diablo viste de Prada 2.mp4").clean_title) >= 0.70, ""),
        ("parse S01E01", parse_media_name("El Juego Del Calamar S01E01 1080p.mkv").season == 1, ""),
        ("parse 1x01", parse_media_name("La que se avecina 12x09.avi").episode == 9, ""),
        ("parse temporada/capitulo", parse_media_name("Cuéntame cómo pasó Temporada 24 Capítulo 3.mp4").episode == 3, ""),
        ("parse T1.E05", parse_media_name("Mujeres.T1.E05.mp4").season == 1, ""),
        ("candidates include head", "Expediente X" in build_candidate_titles(["Expediente X: Creer es la clave"]), ""),
        ("episode boost first", build_search_queries(["El juego del calamar"], None, 1, 1)[0] == "El juego del calamar S01E01", ""),
    ]
    for name, ok, note in checks:
        status = "ok  " if ok else "FAIL"
        if not ok:
            failures += 1
        print(f"[{status}] {name} {note}")

    print()
    print(f"{len(checks) - failures}/{len(checks)} checks passed")
    return 0 if failures == 0 else 1


def cmd_score(args: argparse.Namespace) -> int:
    titles = [title for title in (args.title + args.alt) if title.strip()]
    if not titles or not args.file:
        raise SystemExit("score needs --title and --file")
    candidate_titles = build_candidate_titles(titles)
    parsed = parse_media_name(args.file, not args.no_series_i18n)
    detail = best_score_detail(candidate_titles, parsed.clean_title)

    print(f"file            : {args.file}")
    print(f"parsed          : S={parsed.season} E={parsed.episode} year={parsed.year} quality={parsed.quality}")
    print(f"clean title     : {parsed.clean_title!r}")
    print(f"candidate titles: {candidate_titles}")
    print()
    print(f"best seed       : {detail['expected_title']!r}")
    print(f"expected tokens : {detail['expected_tokens']}")
    print(f"candidate tokens: {detail['candidate_tokens']}")
    print(f"overlap         : {detail['overlap']:.4f}")
    print(f"levenshtein     : {detail['levenshtein']:.4f} x {LEVENSHTEIN_WEIGHT} = {detail['levenshtein'] * LEVENSHTEIN_WEIGHT:.4f}")
    print(f"penalty         : {detail['penalty']:.4f}  extra={detail['bytes_extra']}")
    print(f"SCORE           : {detail['score']:.4f}  ({'ACCEPT' if detail['score'] >= MATCH_THRESHOLD else 'REJECT'} at {MATCH_THRESHOLD})")

    # Full pipeline: size, S/E gates, channel context and the final matchScore.
    settings = Settings(
        series_i18n=not args.no_series_i18n,
        discard_series_in_movies=not args.no_discard_series_in_movies,
        allow_channel_context=not args.no_channel_context,
    )
    chat_title_value = args.chat_title or ""
    verdict = evaluate_message(
        MessageFile(
            chat_id=1,
            message_id=1,
            file_id=1,
            file_name=args.file,
            size_bytes=args.size,
            mime_type=None,
            caption="",
            content_type="messageVideo",
        ),
        titles=titles,
        media_type=args.type,
        release_year=args.year,
        imdb_id=args.imdb,
        season=args.season,
        episode=args.episode,
        settings=settings,
        seen_file_ids=set(),
        chat_title=lambda _chat_id: chat_title_value,
        query_term=args.file,
    )
    print()
    print(f"VERDICT         : {verdict.outcome}")
    if verdict.detail:
        print(f"reason          : {verdict.detail}")
    print(
        f"effective S/E   : {verdict.effective_season if verdict.effective_season is not None else '-'}"
        f"/{verdict.effective_episode if verdict.effective_episode is not None else '-'}"
    )
    if verdict.outcome == ACCEPTED:
        print(f"matchScore      : {verdict.match_score:.3f} ({verdict.detail})")
    return 0


def cmd_queries(args: argparse.Namespace) -> int:
    titles = [title for title in (args.title + args.alt) if title.strip()]
    if not titles:
        raise SystemExit("Need at least one --title")
    candidate_titles = build_candidate_titles(titles)
    localized = (args.type.lower() != "series") or (not args.no_series_i18n)
    report = SearchReport(
        titles=titles,
        candidate_titles=candidate_titles,
        queries=build_search_queries(
            candidate_titles, args.imdb, args.season, args.episode, localized
        ),
    )
    print_queries(report, args)
    print()
    print("episode terms   :", build_episode_terms(args.season, args.episode, localized))
    print("chat S/E terms  :", build_chat_episode_search_terms(
        args.season, args.episode, build_episode_terms(args.season, args.episode, localized), localized
    ))
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    backend = open_backend(args)
    try:
        print(f"Authorized with the {backend.name} backend: {backend.describe()}")
        print(f"Session stored at {session_path(args.session)}")
    finally:
        backend.close()
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    backend = open_backend(args)
    started = time.monotonic()
    try:
        print(f"Backend: {backend.name}")
        report = run_search(backend, args)
        print_queries(report, args)
        print_report(report, args)
        if args.jsonl:
            write_jsonl(report, Path(args.jsonl).expanduser())
        print(f"\nElapsed: {time.monotonic() - started:.1f}s")
    finally:
        backend.close()
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--title", action="append", default=[], help="expected title (repeatable)")
    parser.add_argument("--alt", action="append", default=[], help="alternative title, e.g. the original one (repeatable)")
    parser.add_argument("--type", default="series", choices=["series", "movie"])
    parser.add_argument("--season", type=int)
    parser.add_argument("--episode", type=int)
    parser.add_argument("--year", type=int)
    parser.add_argument("--imdb", help="IMDb id, e.g. tt10919420")
    parser.add_argument("--no-series-i18n", action="store_true",
                        help="series i18n OFF: only numeric S/E patterns (mirrors the setting)")
    parser.add_argument("--no-discard-series-in-movies", action="store_true")
    parser.add_argument("--no-channel-context", action="store_true")


def add_connection_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--backend", default="auto", choices=["auto", "tdlib", "telethon"],
                        help="MTProto backend: tdlib (needs libtdjson), telethon (pure Python), auto")
    parser.add_argument("--api-id", help="Telegram api_id (or TG_API_ID)")
    parser.add_argument("--api-hash", help="Telegram api_hash (or TG_API_HASH)")
    parser.add_argument("--session", default="default", help="session name under the cache dir")
    parser.add_argument("--login", default="qr", choices=["qr", "phone"],
                        help="login flow: qr (default) or phone")
    parser.add_argument("--qr", dest="login", action="store_const", const="qr",
                        help="alias for --login qr")
    parser.add_argument("--phone", help="phone number for --login phone")
    parser.add_argument("--tdjson", help="path to libtdjson for the tdlib backend (or TDJSON_PATH)")
    parser.add_argument("--proxy", help="socks5://host:port or http://host:port (telethon backend)")
    parser.add_argument("--td-verbosity", type=int, default=1, help="TDLib log verbosity (0=fatal)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tg_search_diag",
        description="Reproduce and explain the NuvioTV Telegram search decisions.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    login = subparsers.add_parser("login", help="authorize a TDLib session")
    add_connection_arguments(login)
    login.set_defaults(func=cmd_login)

    queries = subparsers.add_parser("queries", help="print the queries the app would issue (offline)")
    add_common_arguments(queries)
    queries.set_defaults(func=cmd_queries)

    score_parser = subparsers.add_parser("score", help="score one filename offline (full verdict)")
    add_common_arguments(score_parser)
    score_parser.add_argument("--file", required=True, help="file name to score")
    score_parser.add_argument("--size", type=int, default=1024 * 1024 * 1024,
                              help="file size in bytes for the size gate (default 1 GiB)")
    score_parser.add_argument("--chat-title", default="", help="channel title for the channel-context path")
    score_parser.set_defaults(func=cmd_score)

    search = subparsers.add_parser("search", help="run the real search and dump every verdict")
    add_common_arguments(search)
    add_connection_arguments(search)
    search.add_argument("--search-limit", type=int, default=SEARCH_LIMIT,
                        help=f"messages per query/filter (app uses {SEARCH_LIMIT})")
    search.add_argument("--max-results", type=int, default=MAX_RESULTS,
                        help=f"stop after N accepted results, 0 = unlimited (app uses {MAX_RESULTS})")
    search.add_argument("--scan-all", action="store_true",
                        help="ignore the app cap and keep scanning everything")
    search.add_argument("--folder-fallback", dest="folder_fallback", action="store_true", default=True,
                        help="enable the folder/history fallback (default: on, like the app)")
    search.add_argument("--no-folder-fallback", dest="folder_fallback", action="store_false")
    search.add_argument("--force-fallback", action="store_true",
                        help="run the folder/history fallback even when the global search "
                             "found results (diagnostic; the app only runs it when empty)")
    search.add_argument("--jsonl", help="write every row to this JSONL file")
    search.add_argument("--ui-lang", default="es", choices=["es", "en", "other"])
    search.add_argument("--region", default="spain", choices=["spain", "latam", "other"])
    search.set_defaults(func=cmd_search)

    selftest = subparsers.add_parser("selftest", help="parity checks of the ported scorer/parser")
    selftest.set_defaults(func=cmd_selftest)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\nInterrupted", file=sys.stderr)
        return 130
    except TdError as error:
        print(f"TDLib error: {error}", file=sys.stderr)
        return 2
    except TimeoutError as error:
        print(f"Timeout: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())

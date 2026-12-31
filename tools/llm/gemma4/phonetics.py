"""Sudachi 読み + ローマ字音韻距離による字幕修正の厳格ゲート・スパン正規化（v5）。

v5 の強化点（Whisper 音声答え合わせに基づく改善）:
1. 数字（1..10）の和語読み＋英語読み（例: 3 = サン / スリー）の両方を評価し最小距離を採用
   → `3リーデータベース→釣りデータベース` や `3の金感→釣りの金冠` を救出
2. `shrink_span` のひらがな連結を廃止し、末尾の共通ひらがな（例: `におめでとうって`）を正しく切り落とす
   → 末尾希釈による誤爆すり抜けを防止
3. 内部 `SequenceMatcher` の各置換チャンクごとに距離を検証
   → `3の金感→金の金冠`（`3`→`金`）や複数箇所まとめの希釈を確実にブロック
4. 既知の長い固有名詞（5 文字以上）に母音骨格（vowel skeleton）補助判定を追加
   → `達のお年子→タツノオトシゴ` のような子音崩れの取りこぼしを救済
5. 既存の自然な愛称（例: `あずちゃん`）の不要な書き換えを防止
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass

from azkims.reading import ReadingConverter
from azkims.review import levenshtein
from azkims.textnorm import fold_reading, to_katakana

_DIGRAPHS: dict[str, str] = {
    "キャ": "kya", "キュ": "kyu", "キョ": "kyo",
    "ギャ": "gya", "ギュ": "gyu", "ギョ": "gyo",
    "シャ": "sya", "シュ": "syu", "ショ": "syo", "シェ": "sye",
    "ジャ": "zya", "ジュ": "zyu", "ジョ": "zyo", "ジェ": "zye",
    "チャ": "tya", "チュ": "tyu", "チョ": "tyo", "チェ": "tye",
    "ヂャ": "zya", "ヂュ": "zyu", "ヂョ": "zyo",
    "ニャ": "nya", "ニュ": "nyu", "ニョ": "nyo",
    "ヒャ": "hya", "ヒュ": "hyu", "ヒョ": "hyo",
    "ビャ": "bya", "ビュ": "byu", "ビョ": "byo",
    "ピャ": "pya", "ピュ": "pyu", "ピョ": "pyo",
    "ミャ": "mya", "ミュ": "myu", "ミョ": "myo",
    "リャ": "rya", "リュ": "ryu", "リョ": "ryo",
    "ファ": "fa", "フィ": "fi", "フェ": "fe", "フォ": "fo",
    "ティ": "ti", "ディ": "di", "トゥ": "tu", "ドゥ": "du",
    "ウィ": "wi", "ウェ": "we", "ウォ": "wo",
    "ヴァ": "ba", "ヴィ": "bi", "ヴ": "bu", "ヴェ": "be", "ヴォ": "bo",
    "ツァ": "tsa", "ツィ": "tsi", "ツェ": "tse", "ツォ": "tso",
}

_MONOGRAPHS: dict[str, str] = {
    "ア": "a", "イ": "i", "ウ": "u", "エ": "e", "オ": "o",
    "ァ": "a", "ィ": "i", "ゥ": "u", "ェ": "e", "ォ": "o",
    "カ": "ka", "キ": "ki", "ク": "ku", "ケ": "ke", "コ": "ko",
    "ガ": "ga", "ギ": "gi", "グ": "gu", "ゲ": "ge", "ゴ": "go",
    "サ": "sa", "シ": "si", "ス": "su", "セ": "se", "ソ": "so",
    "ザ": "za", "ジ": "zi", "ズ": "zu", "ゼ": "ze", "ゾ": "zo",
    "タ": "ta", "チ": "ti", "ツ": "tsu", "テ": "te", "ト": "to",
    "ダ": "da", "ヂ": "zi", "ヅ": "zu", "デ": "de", "ド": "do",
    "ナ": "na", "ニ": "ni", "ヌ": "nu", "ネ": "ne", "ノ": "no",
    "ハ": "ha", "ヒ": "hi", "フ": "fu", "ヘ": "he", "ホ": "ho",
    "バ": "ba", "ビ": "bi", "ブ": "bu", "ベ": "be", "ボ": "bo",
    "パ": "pa", "ピ": "pi", "プ": "pu", "ペ": "pe", "ポ": "po",
    "マ": "ma", "ミ": "mi", "ム": "mu", "メ": "me", "モ": "mo",
    "ヤ": "ya", "ユ": "yu", "ヨ": "yo",
    "ャ": "ya", "ュ": "yu", "ョ": "yo",
    "ラ": "ra", "リ": "ri", "ル": "ru", "レ": "re", "ロ": "ro",
    "ワ": "wa", "ヲ": "o", "ン": "n", "ヴ": "bu", "ッ": "",
}

_DIGIT_EN: dict[str, str] = {
    "10": "テン",
    "0": "ゼロ",
    "1": "ワン",
    "2": "ツー",
    "3": "スリー",
    "4": "フォー",
    "5": "ファイブ",
    "6": "シックス",
    "7": "セブン",
    "8": "エイト",
    "9": "ナイン",
}
_DIGIT_RE = re.compile(r"10|[0-9]")
_NUM_SEQ_RE = re.compile(r"\d+")
_PUNCT_RE = re.compile(r"[\s・･、。,.!?！？「」『』()（）\[\]～〜\-ー]+")
_KANA_ONLY_RE = re.compile(r"^[ぁ-ゖァ-ヺー・･\s、。,.!?！？]+$")
_KATA_ONLY_RE = re.compile(r"^[ァ-ヺー]+$")
_HIRA_ONLY_RE = re.compile(r"^[ぁ-ゖー]+$")
_HONORIFICS = ("先輩", "先生", "ちゃん", "さん", "たん", "さま", "様", "くん", "殿")
_PROTECTED_NICKNAMES = frozenset(
    {
        "あずちゃん",
        "あずきち",
        "ござる",
        "ござるさん",
        "そらちゃん",
        "ゲス",
        "アズナビ",
        "アズナビボイス",
        "あずナビ",
        "あずナビボイス",
    }
)
_SHORT_ACRONYM_RE = re.compile(r"^[A-Z]{2,3}$")
_ACRONYM_FIX_RE = re.compile(r"^[A-Z]{2,4}$")
_MAX_SPAN_WRONG = 12
_MAX_SPAN_FIX = 14


def _char_class(ch: str) -> str:
    if "\u4e00" <= ch <= "\u9fff" or ch == "々":
        return "kanji"
    if "\u30a1" <= ch <= "\u30fa" or ch == "ー":
        return "kata"
    if "\u3041" <= ch <= "\u3096":
        return "hira"
    if ch.isascii() and ch.isalnum():
        return "ascii"
    return "other"


def to_romaji(kana: str) -> str:
    """カタカナ・英数字混じりの読みを音素比較用のローマ字に変換する（長音は吸収）。"""
    s = to_katakana(unicodedata.normalize("NFKC", kana)).upper()
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "ー":
            i += 1
        elif i + 1 < n and s[i : i + 2] in _DIGRAPHS:
            out.append(_DIGRAPHS[s[i : i + 2]])
            i += 2
        elif ch in _MONOGRAPHS:
            out.append(_MONOGRAPHS[ch])
            i += 1
        elif "A" <= ch <= "Z" or "0" <= ch <= "9":
            out.append(ch.lower())
            i += 1
        else:
            i += 1
    return "".join(out)


def _vowels(romaji: str) -> str:
    return "".join(ch for ch in romaji if ch in "aeiou")


def _reading_variants(text: str, converter: ReadingConverter) -> list[str]:
    """通常読みに加え、数字（1..10）を含む場合は英語読み版も候補として返す。"""
    if text.isascii() and not _DIGIT_RE.search(text):
        return [text.lower()]
    base = text if _KANA_ONLY_RE.match(text) else converter.reading(text)
    variants = [to_romaji(base)]
    if _DIGIT_RE.search(text):
        en_text = _DIGIT_RE.sub(lambda m: _DIGIT_EN[m.group(0)], text)
        en_read = en_text if _KANA_ONLY_RE.match(en_text) else converter.reading(en_text)
        en_rom = to_romaji(en_read)
        if en_rom not in variants:
            variants.append(en_rom)
    return variants


def _min_romaji_dist(w: str, f: str, converter: ReadingConverter) -> tuple[float, float]:
    """(最小ローマ字編集距離比, 最小母音骨格距離比) を返す。"""
    if w.isascii() and f.isascii():
        lw, lf = w.lower(), f.lower()
        d = levenshtein(lw, lf) / max(len(lw), len(lf), 1)
        return d, d
    ws = _reading_variants(w, converter)
    fs = _reading_variants(f, converter)
    best_r = 1.0
    best_v = 1.0
    for rw in ws:
        vw = _vowels(rw)
        for rf in fs:
            rd = levenshtein(rw, rf) / max(len(rw), len(rf), 1)
            best_r = min(best_r, rd)
            vf = _vowels(rf)
            if vw or vf:
                vd = levenshtein(vw, vf) / max(len(vw), len(vf), 1)
                best_v = min(best_v, vd)
    return best_r, best_v


def shrink_span(wrong: str, fix: str) -> tuple[str, str, str, str]:
    """(wrong, fix) の共通前後を切り詰め、自然な単語境界を保った最小スパンを返す。

    ひらがな同士（例: `におめでとうって`）は結合せず正しく切り落とし、
    漢字熟語・カタカナ語・ASCII 単語の途中切断だけを防ぐ。
    """
    pref = 0
    limit = min(len(wrong), len(fix))
    while pref < limit and wrong[pref] == fix[pref]:
        pref += 1
    suff = 0
    while (
        suff < limit - pref
        and wrong[len(wrong) - 1 - suff] == fix[len(fix) - 1 - suff]
    ):
        suff += 1

    raw_w = wrong[pref : len(wrong) - suff]
    raw_f = fix[pref : len(fix) - suff]

    # すでに短い語（6 文字以下）や語尾切れ補完（fix.startswith(wrong)）は単語全体を保つ
    if (len(wrong) <= 6 and len(fix) <= 8 and pref <= 1 and suff <= 2) or (
        fix.startswith(wrong) and len(wrong) <= 8
    ):
        return wrong, fix, raw_w, raw_f

    p, s = pref, suff
    # 漢字・カタカナ・ASCII の途中切断だけ防ぐ（ひらがな助詞・定型句は切る）
    while p > 0:
        prev_c = _char_class(wrong[p - 1])
        next_cw = _char_class(wrong[p]) if p < len(wrong) else prev_c
        next_cf = _char_class(fix[p]) if p < len(fix) else prev_c
        if prev_c in ("kanji", "kata", "ascii") and (prev_c == next_cw or prev_c == next_cf):
            p -= 1
        else:
            break
    while s > 0 and s < len(wrong) - p and s < len(fix) - p:
        next_c = _char_class(wrong[len(wrong) - s])
        prev_cw = _char_class(wrong[len(wrong) - s - 1])
        prev_cf = _char_class(fix[len(fix) - s - 1])
        if next_c in ("kanji", "kata", "ascii") and (next_c == prev_cw or next_c == prev_cf):
            s -= 1
        else:
            break

    while (len(wrong) - p - s) < 2 and (p > 0 or s > 0):
        if s > 0:
            s -= 1
        elif p > 0:
            p -= 1
    # 最小スパン展開後に数字の途中で切れていたら数字全体まで戻す（例: 0局→100局、8局→88局）
    while p > 0 and wrong[p].isdigit() and wrong[p - 1].isdigit():
        p -= 1
    while s > 0 and wrong[len(wrong) - s - 1].isdigit() and wrong[len(wrong) - s].isdigit():
        s -= 1
    # min_fix が 1 文字しか残らない場合も前後へ広げる（例: おり→り を おとおり→おとり に）
    while (len(fix) - p - s) < 2 and (p > 0 or s > 0):
        if p > 0:
            p -= 1
        elif s > 0:
            s -= 1

    return wrong[p : len(wrong) - s], fix[p : len(fix) - s], raw_w, raw_f


def is_orthographic_variant(wrong: str, fix: str, canonical_terms: set[str]) -> bool:
    """意味が同じ単なる表記ゆれ（カタカナ↔ひらがな・中点・句読点のみ）かを判定する。"""
    if _KANA_ONLY_RE.match(wrong) and _KANA_ONLY_RE.match(fix):
        nw = _PUNCT_RE.sub("", to_katakana(wrong))
        nf = _PUNCT_RE.sub("", to_katakana(fix))
        if nw == nf:
            return True
    return bool(fix not in canonical_terms and _PUNCT_RE.sub("", wrong) == _PUNCT_RE.sub("", fix))


def _has_bundled_edits(wrong: str, fix: str) -> bool:
    """無傷の長い文字列（3 文字以上）を内部に挟んで複数箇所を 1 スパンにまとめていないか判定する。"""
    sm = difflib.SequenceMatcher(None, wrong, fix)
    ops = sm.get_opcodes()
    internal_equals = [
        (i2 - i1)
        for idx, (tag, i1, i2, _j1, _j2) in enumerate(ops)
        if tag == "equal" and 0 < idx < len(ops) - 1
    ]
    return any(length >= 3 for length in internal_equals)


def _worst_subchunk_dist(
    wrong: str,
    fix: str,
    converter: ReadingConverter,
) -> float:
    """内部にひらがな助詞等の共通部分を挟んで 2 箇所以上を置換している場合、各片の最大距離を返す。"""
    sm = difflib.SequenceMatcher(None, wrong, fix)
    ops = sm.get_opcodes()
    # 内部の共通部分が漢字熟語の一部（例: 金感→金冠 の 金）だけのときは単語内なので分割しない
    has_sep = any(
        tag == "equal" and 0 < idx < len(ops) - 1 and _char_class(wrong[i1]) in ("hira", "other")
        for idx, (tag, i1, _i2, _j1, _j2) in enumerate(ops)
    )
    if not has_sep:
        return 0.0
    # ひらがな区切りごとに両側を分割して距離を測る（漢字熟語は丸ごと保つ）
    parts_w = re.split(r"[ぁ-ゖ、。,.!?！？\s]+", wrong)
    parts_f = re.split(r"[ぁ-ゖ、。,.!?！？\s]+", fix)
    if len(parts_w) != len(parts_f) or len(parts_w) < 2:
        return 0.0
    worst = 0.0
    for sw, sf in zip(parts_w, parts_f, strict=False):
        if not sw or not sf or sw == sf:
            continue
        d, _ = _min_romaji_dist(sw, sf, converter)
        worst = max(worst, d)
    return worst


def _breaks_honorific(wrong: str, fix: str) -> bool:
    """wrong の末尾にある敬称（先輩・さん・ちゃん等）を fix が落としたり別敬称に変えていないか。"""
    return any(wrong.endswith(hon) and not fix.endswith(hon) for hon in _HONORIFICS)


def _self_expansion(wrong: str, fix: str, src_utterance: str) -> bool:
    """wrong の反復展開（例: ジャキン→じゃきんじゃきん）や複数出現語への増殖を防ぐ。"""
    kw = _PUNCT_RE.sub("", to_katakana(wrong))
    kf = _PUNCT_RE.sub("", to_katakana(fix))
    if len(kw) >= 2 and kf.count(kw) >= 2:
        return True
    return bool(src_utterance and src_utterance.count(wrong) >= 2 and wrong in fix)


def canonicalize_from_vocab(
    fix: str,
    converter: ReadingConverter,
    exact_vocab: dict[str, str],
) -> str:
    """fix が辞書・タイムスタンプ語彙の正式表記と読み完全一致なら正式表記へ揃える。"""
    if not exact_vocab or fix in exact_vocab.values():
        return fix
    rf = fold_reading(converter.reading(fix))
    if len(rf) >= 4 and rf in exact_vocab:
        return exact_vocab[rf]
    return fix


def _raw_reading(text: str, converter: ReadingConverter) -> str:
    if text.isascii():
        return text.lower()
    return converter.reading(text)


@dataclass(frozen=True)
class PhoneticResult:
    min_wrong: str
    min_fix: str
    reading_wrong: str
    reading_fix: str
    romaji_dist: float
    kana_dist: float
    pure_insertion: bool
    pure_deletion: bool
    orthographic_only: bool
    known_target: bool
    verdict: str  # "ok" | "warn" | "reject"
    reject_reason: str = ""


def assess_phonetics(
    wrong: str,
    fix: str,
    converter: ReadingConverter,
    *,
    canonical_terms: set[str] | None = None,
    domain_vocab: set[str] | None = None,
    src_utterance: str = "",
    max_dist_general: float = 0.30,
    max_dist_domain: float = 0.42,
    max_dist_domain_long: float = 0.46,
) -> PhoneticResult:
    """修正案 `(wrong -> fix)` の音韻距離と妥当性を厳格に評価する。"""
    canon = canonical_terms or set()
    vocab = (domain_vocab or set()) | canon
    min_w, min_f, raw_w, raw_f = shrink_span(wrong, fix)

    pure_ins = len(raw_w) == 0 and len(raw_f) > 0
    pure_del = len(raw_f) == 0 and len(raw_w) > 0
    ortho = is_orthographic_variant(min_w, min_f, canon)

    rw_min = _raw_reading(min_w, converter)
    rf_min = _raw_reading(min_f, converter)
    rom_dist, vowel_dist = _min_romaji_dist(min_w, min_f, converter)
    kana_dist = (
        rom_dist
        if (min_w.isascii() and min_f.isascii())
        else levenshtein(rw_min, rf_min) / max(len(rw_min), len(rf_min), 1)
    )

    if (
        len(raw_w) >= 2
        and len(raw_f) >= 2
        and (len(min_w) - len(raw_w) >= 4)
        and min_f not in vocab
        and fix not in vocab
    ):
        raw_dist, _ = _min_romaji_dist(raw_w, raw_f, converter)
        rom_dist = max(rom_dist, raw_dist)

    known_target = (
        fix in vocab
        or min_f in vocab
        or raw_f in vocab
        or any(t in min_f for t in canon if len(t) >= 3)
    )
    if known_target:
        limit = max_dist_domain_long if len(min_f) >= 6 else max_dist_domain
    else:
        # 2 字漢字熟語で片方の漢字が一致する同音変換（例: 海装→海藻）だけ少し緩和
        kanji_pair_share = (
            len(min_w) == 2
            and len(min_f) == 2
            and all(_char_class(c) == "kanji" for c in min_w + min_f)
            and (min_w[0] == min_f[0] or min_w[1] == min_f[1])
        )
        limit = 0.34 if kanji_pair_share else max_dist_general

    def _rej(reason: str) -> PhoneticResult:
        return PhoneticResult(
            min_w, min_f, rw_min, rf_min, round(rom_dist, 3), round(kana_dist, 3),
            pure_ins, pure_del, ortho, known_target, "reject", reason,
        )

    if ortho:
        return _rej("単なる表記ゆれ")
    if min_w in _PROTECTED_NICKNAMES or wrong in _PROTECTED_NICKNAMES:
        return _rej("自然な愛称・用語の書き換え")
    if len(min_w) < 2 or len(min_f) < 2:
        return _rej("置換スパンが短すぎる")
    if len(min_w) > _MAX_SPAN_WRONG or len(min_f) > _MAX_SPAN_FIX:
        return _rej(f"置換スパンが長すぎる ({len(min_w)}->{len(min_f)}文字)")
    # 異なる数字への勝手な書き換え（例: 100局耐久→88曲耐久、11局→88曲）を禁止
    nums_w = _NUM_SEQ_RE.findall(min_w)
    nums_f = _NUM_SEQ_RE.findall(min_f)
    if nums_w and nums_f and nums_w != nums_f:
        return _rej(f"数値の書き換え ({'/'.join(nums_w)}->{'/'.join(nums_f)})")
    # 短い英字略語（例: SR→SSR, HP→MP）を別の略語へ書き換える誤爆を禁止
    if _SHORT_ACRONYM_RE.match(min_w) and _ACRONYM_FIX_RE.match(min_f) and min_w != min_f:
        return _rej("短い英字略語の書き換え")
    # 2 文字の純カタカナ語を倍以上の別語へ展開する誤爆（例: ゲス→ゲッサー）を禁止
    if _KATA_ONLY_RE.match(min_w) and len(min_w) <= 2 and len(min_f) >= len(min_w) * 2:
        return _rej("短いカタカナ語の過剰展開")
    # ひらがな 2 文字だけの部分置換（例: ある→わる、やず→あず）は文脈衝突しやすいので禁止
    # （ただし辞書正式名への修正 例: あき→AZKi は許容）
    if _HIRA_ONLY_RE.match(min_w) and len(min_w) <= 2 and not known_target:
        return _rej("短すぎるひらがな置換")
    # 1 文字漢字をそのまま同音のカタカナに変えるだけ（例: 蜂がも→ハチがも）の表記ゆれを禁止
    if (
        rom_dist == 0.0
        and len(raw_w) == 1
        and _char_class(raw_w) == "kanji"
        and _KATA_ONLY_RE.match(raw_f)
    ):
        return _rej("漢字→カタカナの単なる表記ゆれ")
    if _has_bundled_edits(min_w, min_f):
        return _rej("複数箇所を 1 スパンにまとめている")
    if _breaks_honorific(min_w, min_f):
        return _rej("敬称が脱落・改変されている")
    if _self_expansion(min_w, min_f, src_utterance):
        return _rej("自己増殖する置換")
    if any(ch in min_f for ch in "！!？?、。") and not any(ch in min_w for ch in "！!？?、。"):
        return _rej("句読点・感嘆符の追加")
    if pure_ins and not known_target:
        return _rej("原文に無い語の純粋挿入")
    if pure_ins and known_target:
        prefix_completion = len(min_w) >= 3 and min_f.startswith(min_w) and len(raw_f) <= 4
        if not prefix_completion and (len(raw_f) > 2 or rom_dist > 0.35):
            return _rej("原文に無い語の補完")
    if pure_del:
        return _rej("純粋削除（言い直し・語尾削除等）")

    # 内部に複数の非連続置換がある場合（例: `3の金感→金の金冠` の `3`→`金`）、各片の乖離も検査
    sub_worst = _worst_subchunk_dist(min_w, min_f, converter)
    if sub_worst > max(limit, 0.45):
        return _rej(f"一部置換片の発音乖離が大きい (sub={sub_worst:.2f})")

    # 長い既知固有名詞（例: タツノオトシゴ）では母音骨格が極めて近ければ子音崩れを少し救済
    vowel_ok = known_target and len(min_f) >= 5 and rom_dist <= 0.52 and vowel_dist <= 0.30
    if rom_dist > limit and not vowel_ok:
        return _rej(f"発音乖離が大きい (romaji={rom_dist:.2f} > {limit:.2f})")

    verdict = "warn" if rom_dist > limit - 0.08 else "ok"
    return PhoneticResult(
        min_w, min_f, rw_min, rf_min, round(rom_dist, 3), round(kana_dist, 3),
        pure_ins, pure_del, False, known_target, verdict, "",
    )

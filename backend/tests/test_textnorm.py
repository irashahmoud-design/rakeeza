from app.textnorm import STOP_WORDS, light, query_tokens, search_text


def test_light_converts_both_arabic_digit_sets():
    assert light("٠١٢٣٤٥٦٧٨٩ ۰۱۲۳۴۵۶۷۸۹") == "0123456789 0123456789"
    assert light("عام 2025") == "عام 2025"


def test_light_removes_direction_marks_and_unifies_shapes():
    assert light("‏مجلس‫ ⁦الإدارة⁩﻿؜‍") == "مجلس الإدارة"
    assert light("ﻻ") == "لا"  # Presentation form becomes two plain letters


def test_light_keeps_tashkeel_and_handles_empty():
    assert light("مُعتمَد") == "مُعتمَد"
    assert light("") == "" and light(None) == ""


def test_search_text_removes_tashkeel():
    assert search_text("عُقِدَ اجتماعٌ") == search_text("عقد اجتماع") == "عقد اجتماع"


def test_search_text_unifies_hamza_and_taa():
    assert search_text("إدارة أعضاء آلية") == "اداره اعضاء اليه"
    assert search_text("على") == search_text("علي")


def test_search_text_unifies_digits_and_punctuation():
    assert search_text("١٬٢٥٠٬٠٠٠ ريال") == search_text("1,250,000 ريال") == "1 250 000 ريال"


def test_search_text_strips_prefixes():
    assert search_text("الميزانية والميزانية بالميزانية كالميزانية فالميزانية للميزانية") == " ".join(["ميزانيه"] * 6)


def test_search_text_keeps_short_words():
    assert search_text("الله") == "الله"      # Only two letters remain after the article
    assert search_text("والد") == "والد"
    assert search_text("المال") == "مال"      # Three letters remain


def test_query_tokens_drop_stop_words_and_short_words():
    assert query_tokens("هل تم اعتماد الميزانية من مجلس الإدارة و ب على ذلك") == ["اعتماد", "ميزانيه", "مجلس", "اداره", "موازنه"]
    assert "علي" in STOP_WORDS and "الي" in STOP_WORDS  # Same normalization on the list


def test_query_tokens_unique_in_first_seen_order():
    assert query_tokens("لائحة الميزانية واللائحة ميزانية محضر") == ["لائحه", "ميزانيه", "محضر", "نظام", "موازنه"]
    assert query_tokens("محضر القرار المحضر قرار") == ["محضر", "قرار"]


def test_query_tokens_limit():
    text = " ".join(f"كلمة{i}" for i in range(60))
    assert len(query_tokens(text)) == 25
    assert query_tokens(text, limit=3) == ["كلمه0", "كلمه1", "كلمه2"]


def test_synonyms_are_added_after_original_words():
    assert query_tokens("اعتماد الموازنة") == ["اعتماد", "موازنه", "ميزانيه"]
    assert query_tokens("اعتماد الميزانية") == ["اعتماد", "ميزانيه", "موازنه"]
    assert query_tokens("المراجع الخارجي") == ["مراجع", "خارجي", "مدقق", "محاسب"]
    assert query_tokens("الميزانية والموازنة") == ["ميزانيه", "موازنه"]  # No duplicates


def test_synonyms_total_limit():
    text = "ميزانية مدقق قوائم لائحة عمومية " + " ".join(f"كلمة{i}" for i in range(60))
    tokens = query_tokens(text)
    assert len(tokens) == 30 and "كلمه19" in tokens and "كلمه20" not in tokens  # 25 original words
    assert tokens[25:] == ["موازنه", "مراجع", "محاسب", "بيانات", "نظام"]  # Then synonyms, up to 30


def test_query_tokens_are_safe_for_tsquery():
    tokens = query_tokens("ميزانية & (محضر | !قرار) :* 'اقتباس' <-> \\ نهاية")
    assert tokens and all(t.isalnum() for t in tokens)

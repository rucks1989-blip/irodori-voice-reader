import unittest
from pathlib import Path

from kurisu_voice.engine import KurisuVoice
from kurisu_voice.planner import build_plan
from kurisu_voice.profiles import default_profile
from kurisu_voice.splitter import natural_cut


ROOT = Path(__file__).resolve().parents[1]


def planner_profile(target=120, hard_limit=140):
    profile = default_profile()
    profile.update({
        "target_chars": target,
        "storyteller_target_chars": target,
        "backtrack_chars": 40,
        "forward_chars": 20,
        "hard_max_chars": hard_limit,
        "preserve_dialogue": True,
        "split_adjacent_dialogue": False,
        "speaker_switch_enabled": False,
    })
    return profile


class PlannerBoundaryTests(unittest.TestCase):
    def test_sentence_before_target_is_selected(self):
        text = "あ" * 114 + "。" + "い" * 80
        cut, reason = natural_cut(text, 120, 40, True, 20, 140)
        self.assertEqual((cut, reason), (115, "sentence"))

    def test_sentence_after_target_is_selected_within_hard_limit(self):
        text = "あ" * 124 + "。" + "い" * 80
        cut, reason = natural_cut(text, 120, 40, True, 20, 140)
        self.assertEqual((cut, reason), (125, "sentence"))

    def test_sentence_priority_beats_nearer_comma(self):
        text = "あ" * 109 + "、" + "い" * 14 + "。" + "う" * 80
        cut, reason = natural_cut(text, 120, 40, True, 20, 140)
        self.assertEqual((cut, reason), (125, "sentence"))

    def test_missing_boundary_uses_hard_cut(self):
        cut, reason = natural_cut("あ" * 200, 120, 40, True, 20, 140)
        self.assertEqual((cut, reason), (120, "hard"))

    def test_dialogue_boundary_is_extended_instead_of_cut_inside(self):
        text = "あ" * 110 + "「" + "う" * 8 + "。" + "え" * 5 + "」" + "お" * 30
        cut, reason = natural_cut(text, 120, 40, True, 20, 140)
        self.assertEqual(reason, "sentence")
        self.assertTrue(text[:cut].endswith("」"))
        self.assertLessEqual(cut, 140)

    def test_hard_max_chars_is_not_exceeded_by_forward_candidate(self):
        text = "あ" * 124 + "。" + "い" * 80
        cut, reason = natural_cut(text, 120, 40, True, 20, 120)
        self.assertEqual((cut, reason), (120, "hard"))
        self.assertLessEqual(cut, 120)

    def test_short_text_stays_one_chunk(self):
        plan = build_plan("短い文章です。", planner_profile(), ROOT)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["text"], "短い文章です。")

    def test_character_tag_boundaries_are_preserved(self):
        profile = planner_profile(target=20, hard_limit=30)
        profile["speaker_switch_enabled"] = True
        text = "【A】" + "あ" * 20 + "。" + "【B】" + "い" * 8 + "。"
        plan = build_plan(text, profile, ROOT)
        self.assertEqual([item.get("speaker_name") for item in plan], ["A", "B"])
        self.assertTrue(all("【" not in item["text"] and "】" not in item["text"] for item in plan))

    def test_extension_sources_use_the_same_common_plan(self):
        text = "あ" * 124 + "。" + "い" * 80
        plans = {
            source: build_plan(text, planner_profile(), ROOT)
            for source in ("chatgpt", "gemini", "selection")
        }
        self.assertEqual(plans["chatgpt"], plans["gemini"])
        self.assertEqual(plans["gemini"], plans["selection"])

    def test_split_options_keep_target_and_hard_max_separate(self):
        engine = KurisuVoice(ROOT, default_profile(), None)
        profile = engine._split_profile("テスト", {
            "enabled": True,
            "target_seconds": 25,
            "max_chars": 240,
            "strategy": "v5_sref",
            "preserve_dialogue": True,
            "keep_character_tags_separate": True,
        })
        self.assertEqual(profile["target_chars"], 240)
        self.assertEqual(profile["hard_max_chars"], 240)
        self.assertEqual(profile["split_strategy"], "v5_sref")

    def test_v3_does_not_split_below_limit_even_with_multiple_sentences_and_quotes(self):
        profile = default_profile()
        profile.update({"split_strategy": "v3", "target_chars": 120, "hard_max_chars": 120, "speaker_switch_enabled": False})
        text = "一文目です。「セリフ一。」二文目です。「セリフ二。」三文目です。"
        self.assertLessEqual(len(text), 120)
        plan = build_plan(text, profile, ROOT)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["text"], text)

    def test_v3_splits_inside_oversized_dialogue_by_punctuation(self):
        profile = default_profile()
        profile.update({"split_strategy": "v3", "target_chars": 50, "hard_max_chars": 50, "speaker_switch_enabled": False})
        text = "「" + "あ" * 30 + "！" + "い" * 30 + "」"
        plan = build_plan(text, profile, ROOT)
        self.assertEqual(len(plan), 2)
        self.assertTrue(plan[0]["text"].endswith("！"))
        self.assertLessEqual(len(plan[0]["text"]), 50)

    def test_v5_sref_does_not_split_below_240_and_prefers_nearest_period(self):
        profile = default_profile()
        profile.update({"split_strategy": "v5_sref", "target_chars": 240, "hard_max_chars": 240, "speaker_switch_enabled": False})
        short_text = "地の文。「会話文です。二文目です。」終わりの文。"
        self.assertLessEqual(len(short_text), 240)
        self.assertEqual(len(build_plan(short_text, profile, ROOT)), 1)

        # Exceeds 240: should pick period closest to 240 over earlier period or nearer comma
        long_text = "あ" * 100 + "。" + "い" * 110 + "。" + "う" * 15 + "、" + "え" * 60 + "。"
        plan = build_plan(long_text, profile, ROOT)
        self.assertGreaterEqual(len(plan), 2)
        self.assertEqual(len(plan[0]["text"]), 212)
        self.assertTrue(plan[0]["text"].endswith("。"))

    def test_v5_sref_falls_back_exclamation_then_comma_then_hard(self):
        profile = default_profile()
        profile.update({"split_strategy": "v5_sref", "target_chars": 50, "hard_max_chars": 50, "speaker_switch_enabled": False})
        excl = "あ" * 35 + "！" + "い" * 10 + "、" + "う" * 20
        self.assertTrue(build_plan(excl, profile, ROOT)[0]["text"].endswith("！"))
        comma = "あ" * 38 + "、" + "い" * 30
        self.assertTrue(build_plan(comma, profile, ROOT)[0]["text"].endswith("、"))
        hard = "あ" * 80
        self.assertEqual(len(build_plan(hard, profile, ROOT)[0]["text"]), 50)

    def test_v5_pdd_cpu_uses_80_char_default_and_gpu_uses_240(self):
        engine = KurisuVoice(ROOT, default_profile(), None)
        cpu_profile = engine._split_profile("テスト", {"enabled": True, "strategy": "v5_pdd_cpu"})
        gpu_profile = engine._split_profile("テスト", {"enabled": True, "strategy": "v5_pdd"})
        self.assertEqual(cpu_profile["split_strategy"], "v5_pdd")
        self.assertEqual(cpu_profile["target_chars"], 80)
        self.assertEqual(gpu_profile["split_strategy"], "v5_pdd")
        self.assertEqual(gpu_profile["target_chars"], 240)

        long_text = "あ" * 60 + "。" + "い" * 60 + "。" + "う" * 60 + "。"
        cpu_plan = engine.plan(long_text, {"enabled": True, "strategy": "v5_pdd_cpu"})
        gpu_plan = engine.plan(long_text, {"enabled": True, "strategy": "v5_pdd"})
        self.assertGreaterEqual(len(cpu_plan), 3)
        self.assertTrue(all(len(c["text"]) <= 80 for c in cpu_plan))
        self.assertEqual(len(gpu_plan), 1)


if __name__ == "__main__":
    unittest.main()

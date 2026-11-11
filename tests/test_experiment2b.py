import unittest

from audience_intelligence.experiment2b_relevance import evaluate_relevance


def candidate(title, description="", tags="", family_ids="angle-01", query_groups="core_pm_approved"):
    return {"title": title, "description": description, "tags": tags, "family_ids": family_ids, "query_groups": query_groups}


class Experiment2BRelevanceTests(unittest.TestCase):
    def test_known_off_topic_examples_are_rejected(self):
        examples = ["Why Gen Z Is Angry, Anxious & Losing Trust in the System", "This Restaurant Makes Crores A Day But Struggled For Years", "The Business of Adult Content", "The Real Stock Market Story", "How to Develop a Deep Powerful Voice", "Democracy Under Pressure and Civil Discourse"]
        for title in examples:
            with self.subTest(title=title):
                result = evaluate_relevance(candidate(title, family_ids="supplementary-06-struggle-discussion", query_groups="supplementary_long_form"))
                self.assertFalse(result.passed)

    def test_intentional_gain_and_bulking_are_rejected_before_metadata_rescue(self):
        for title in ("FREE Diet Plan For Muscle Gain", "Only 3 Meal Bulk Up Diet Plan", "How to Gain Weight Fast for Skinny People", "5 Best Foods For Rapid Weight Gain Naturally", "Sudden Weight Loss? Tips for Healthy Weight Gain", "How to Gain Weight in Lean PCOS"):
            result = evaluate_relevance(candidate(title, description="Weight loss links and obesity keywords"))
            self.assertFalse(result.passed)
            self.assertEqual(result.rule, "reject_intentional_weight_gain_or_bulking")

    def test_weight_regain_is_not_confused_with_intentional_gain(self):
        result = evaluate_relevance(candidate("Why I gained the weight back after weight loss"))
        self.assertTrue(result.passed)

    def test_direct_weight_loss_and_obesity_titles_pass(self):
        for title in ("Why Losing Weight Feels Impossible", "My Weight Loss Journey", "Living With Obesity in India", "How to Maintain Weight Loss", "90kg to 65kg Without Starving", "वजन कम करने का सही तरीका"):
            with self.subTest(title=title):
                self.assertTrue(evaluate_relevance(candidate(title)).passed)

    def test_approved_condition_requires_weight_management_context(self):
        rejected = evaluate_relevance(candidate("Complete Thyroid Guide", description="Symptoms and diagnosis"))
        passed = evaluate_relevance(candidate("Thyroid Problems Explained", description="Why you are not losing weight and how thyroid affects weight loss."))
        self.assertFalse(rejected.passed)
        self.assertTrue(passed.passed)

    def test_approved_condition_weight_gain_title_is_substantive(self):
        self.assertTrue(evaluate_relevance(candidate("Thyroid and Weight Gain After 40")).passed)
        self.assertTrue(evaluate_relevance(candidate("PCOS Symptoms and Weight Gain")).passed)

    def test_generic_weight_gain_is_not_rescued_by_tags_alone(self):
        result = evaluate_relevance(candidate("Weight Gain after Delivery and Pregnancy Tips", tags="weight loss | lose weight"))
        self.assertFalse(result.passed)

    def test_broad_angle_and_podcast_provenance_cannot_pass_alone(self):
        result = evaluate_relevance(candidate("An Indian Podcast About Confidence", family_ids="angle-16 | supplementary-06-struggle-discussion", query_groups="core_pm_approved | supplementary_long_form"))
        self.assertFalse(result.passed)
        self.assertEqual(result.rule, "reject_broad_or_supplementary_provenance_without_explicit_topic_context")

    def test_medication_requires_explicit_weight_management_metadata(self):
        rejected = evaluate_relevance(candidate("Ozempic Explained", description="Diabetes medicine overview"))
        passed = evaluate_relevance(candidate("Ozempic Explained", description="A discussion of obesity and weight loss treatment"))
        self.assertFalse(rejected.passed)
        self.assertTrue(passed.passed)


if __name__ == "__main__":
    unittest.main()

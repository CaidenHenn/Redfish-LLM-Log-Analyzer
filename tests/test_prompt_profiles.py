import unittest

from services.llm_manager import prompt_profiles


class PromptProfileTests(unittest.TestCase):
    def test_included_profiles_are_loadable(self):
        available = {item["id"] for item in prompt_profiles.available_profiles()}
        self.assertEqual(
            available,
            {"application", "general", "redfish", "security_event"},
        )
        for name in available:
            profile = prompt_profiles.load_profile(name)
            self.assertEqual(profile["id"], name)
            self.assertTrue(profile["system_one"]["question"])
            self.assertTrue(profile["reasoning"]["system_prompt"])

    def test_redfish_profile_preserves_existing_prompts(self):
        profile = prompt_profiles.load_profile("redfish")
        self.assertIn("Redfish", profile["system_one"]["question"])
        self.assertEqual(
            profile["reasoning"]["system_prompt"],
            "You are a cautious Redfish hardware incident analyst.",
        )
        self.assertIn("raw_json", profile["reasoning"]["context_fields"])

    def test_profile_name_cannot_escape_profile_directory(self):
        with self.assertRaises(ValueError):
            prompt_profiles.load_profile("../redfish")


if __name__ == "__main__":
    unittest.main()

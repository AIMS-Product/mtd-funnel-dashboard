import unittest

import aggregates
import build


class TravisSetterCreditTest(unittest.TestCase):
    def test_exact_won_opportunity_credited_without_changing_campaign(self):
        lead = "lead_fUFzeyooWCodMmEiBoIeeNI4E5r0CKK5NBqiPtZiOP5"
        opportunity = "oppo_wqNWF5184LxZM6zGXEK3AQuygg5AP6Ag7VccxkmB0nW"
        setter = build.won_setter({"id": opportunity, "lead_id": lead}, {})
        self.assertEqual(setter, "Elias Arosemena")
        self.assertEqual(build.won_setter({"id": opportunity, "lead_id": "other"}, {}), "Marketing / Unassigned")
        self.assertEqual(build.won_setter({"id": "other", "lead_id": lead}, {"setter_name": "Pearl"}), "Pearl")
        win = {"channel": "Instagram", "setter": setter, "owner": "Christian Hartwell",
               "utm_campaign": "Unattributed", "utm_content": "Unattributed",
               "package": "Bronze", "revenue": 5997, "setter_display_credit": True}
        result = aggregates.build_breakdowns([], [win], {})["channels"]["Instagram"]
        self.assertEqual((result["setters"][0]["value"], result["setters"][0]["closed_won"],
                          result["setters"][0]["revenue"]), ("Elias Arosemena", 1, 5997))
        self.assertEqual(result["drilldowns"], [])
        self.assertEqual(result["packages"][0]["revenue"], 5997)
        another = {**win, "setter_display_credit": False, "revenue": 1200}
        mixed = aggregates.build_breakdowns([], [win, another], {})["channels"]["Instagram"]
        self.assertEqual(mixed["drilldowns"][0]["revenue"], 1200)
        self.assertEqual(mixed["setters"][0]["revenue"], 7197)


if __name__ == "__main__":
    unittest.main()

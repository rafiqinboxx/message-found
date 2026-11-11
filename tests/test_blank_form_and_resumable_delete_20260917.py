"""Demo blockers fixed 2026-09-17: a blank New Research form (L50) and deleting a stopped RESUMABLE project.

Offline only: temporary databases, the approved demo replay, no provider call.
"""
import tempfile
import unittest
from pathlib import Path

from audience_intelligence.app.service import ResearchService
from audience_intelligence.app.workspace_views import _new_research_page

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "walking_skeleton_stage1.json"
OWNER = {"version": "private-owner-v1"}
ADMIN = {"role": "ADMIN", "id": "u"}


def _form(page: str) -> str:
    return page.split("data-depth-form", 1)[1].split("</form>")[0]


def _value(form: str, field_id: str) -> str:
    return form.split(f'id="{field_id}"', 1)[1].split('value="', 1)[1].split('"', 1)[0]


class BlankNewResearchForm(unittest.TestCase):
    def test_a_fresh_form_starts_with_empty_company_and_topic(self):
        form = _form(_new_research_page("csrf", "", user=ADMIN, founder=OWNER))
        self.assertEqual((_value(form, "f-company"), _value(form, "f-topic"), _value(form, "f-website")), ("", "", ""))
        self.assertNotIn("Demo Financial Services Company", form)
        self.assertNotIn("Financial freedom", form)
        # Nothing else about the form moved: same fields, required flags, default depth and estimate.
        self.assertIn('name="company_name"', form); self.assertIn('name="topic"', form)
        self.assertEqual(form.count(" required"), 2)
        self.assertIn("40 credits · 45 min", form)
        self.assertNotIn("target_market", form)

    def test_values_survive_a_validation_error_exactly(self):
        entered = {"company_name": 'Acme "Homes" & Co', "company_website": "acme.example", "topic": "Should I buy or rent?"}
        form = _form(_new_research_page("csrf", "Describe the problem in 4–15 words.", user=ADMIN, founder=OWNER,
                                        values=entered))
        self.assertEqual(_value(form, "f-company"), "Acme &quot;Homes&quot; &amp; Co")
        self.assertEqual(_value(form, "f-topic"), "Should I buy or rent?")
        self.assertEqual(_value(form, "f-website"), "acme.example")

    def test_a_field_the_founder_cleared_stays_cleared_after_an_error(self):
        form = _form(_new_research_page("csrf", "Topic is required.", user=ADMIN, founder=OWNER,
                                        values={"company_name": "Acme", "company_website": "", "topic": ""}))
        self.assertEqual((_value(form, "f-company"), _value(form, "f-topic")), ("Acme", ""))


class DeletingAResumableProject(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.service = ResearchService.from_config(CONFIG, Path(self.tmp.name) / "app.sqlite3")
        self.service.initialize_admin("admin@example.test", "Admin", "correct horse battery staple", "W")
        self.user = self.service.repository.user_by_email("admin@example.test")
        self.service.coordinator.approved_demo_stage_seconds = 0
        self.ids = []
        for depth in (1000, 2000, 3000):
            pid = self.service.create_research(self.user, company_name="Demo Financial Services Company",
                                               topic="Financial Freedom", target_market="India", depth=depth,
                                               approved_demo=True)
            self.service.coordinator.wait(pid, timeout=30)
            self.ids.append(pid)

    def _set_status(self, project_id, status):
        with self.service.database.transaction() as c:
            c.execute("UPDATE research_projects SET status=? WHERE id=?", (status, project_id))

    def _counts(self, project_id):
        with self.service.database.connect() as c:
            return {t: c.execute(f"SELECT COUNT(*) FROM {t} WHERE project_id=?", (project_id,)).fetchone()[0]
                    for t in ("source_jobs", "sources", "evidence", "findings", "demo_outputs", "execution_ledger")}

    def test_a_resumable_project_can_be_deleted_and_keeps_its_records(self):
        target, other, running = self.ids
        self._set_status(target, "RESUMABLE")
        before_target, before_other = self._counts(target), self._counts(other)
        self.assertEqual(self.service.delete_projects([target], self.user), 1, "previously a silent no-op")
        visible = {r["id"] for r in self.service.repository.projects(str(self.user["workspace_id"]))}
        self.assertNotIn(target, visible)
        self.assertEqual(visible, {other, running})
        after = self._counts(target)
        self.assertEqual(after["execution_ledger"], before_target["execution_ledger"] + 1, "one PROJECT_SOFT_DELETED event")
        self.assertEqual({k: v for k, v in after.items() if k != "execution_ledger"},
                         {k: v for k, v in before_target.items() if k != "execution_ledger"}, "nothing is removed")
        self.assertEqual(self._counts(other), before_other)
        # A deleted project can no longer be resumed through the web action.
        with self.assertRaises(KeyError):
            self.service.resume(target, self.user)

    def test_active_projects_are_still_refused(self):
        _, _, running = self.ids
        for status in ("RUNNING", "QUEUED", "SYNTHESIZING", "CANCEL_REQUESTED"):
            with self.subTest(status=status):
                self._set_status(running, status)
                self.assertEqual(self.service.delete_projects([running], self.user), 0)
        visible = {r["id"] for r in self.service.repository.projects(str(self.user["workspace_id"]))}
        self.assertIn(running, visible)


if __name__ == "__main__":
    unittest.main()

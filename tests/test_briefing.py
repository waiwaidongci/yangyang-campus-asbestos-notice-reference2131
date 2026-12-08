"""Two-slot gate/visitor briefs keep verbatim quotations and gate-specific rules."""
from service.errors import ServiceError
from tests.test_cycle import EvidenceCase


def gate_row(document, gate, number, quotation, *, notice_kind="announcement", window=(650, 702)):
    return {
        "operation": "upsert", "scope": "published", "starts": 10, "until": 100,
        "document": document,
        "record": {
            "heading": f"{gate}-{number}-heading", "quotation": quotation,
            "campus": "songlan", "building": "north-learning",
            "aliases": ["北园 学习楼", "北园 教学楼"], "zone_id": "north-hall-206",
            "zones": ["连廊 206", "206 corridor"], "window": list(window),
            "kind": notice_kind, "notice_number": number, "gate": gate,
        },
    }


class GateBriefTests(EvidenceCase):
    def seed_gates(self):
        self.seed()
        rows = [
            gate_row("north-1", "north", 28, "原文N：北门 206 连廊停用，门岗可据此拒入。"),
            gate_row("north-2", "north", 27, "原文N2：同一 206 连廊北门停用的同义复述。"),
            gate_row("west-1", "west", 26, "原文W：请绕行西门前往 206 连廊。"),
            gate_row("east-1", "east", 25, "原文E：东门仅保留一句例外。"),
        ]
        self.patch("gate-edition", rows)
        self.open_file()

    def brief(self, brief_id, purpose, gate=None):
        body = {"file": self.sample["file"]["file"], "actor": self.sample["file"]["actor"],
                "turn": 1, "brief": brief_id, "purpose": purpose}
        if gate is not None:
            body["gate"] = gate
        return self.call("prepare-gate-brief", body)

    def test_guard_brief_keeps_only_north_closure_slot(self):
        self.seed_gates()
        result = self.brief("brief-guard", "guard")
        self.assertEqual([item["gate"] for item in result["excerpts"]], ["north"])
        self.assertEqual(result["excerpts"][0]["document"], "north-1")
        self.assertEqual(len(result["excerpts"]), 1)

    def test_visitor_brief_keeps_only_west_detour_slot(self):
        self.seed_gates()
        result = self.brief("brief-visitor", "visitor")
        self.assertEqual([item["gate"] for item in result["excerpts"]], ["west"])
        self.assertEqual(result["excerpts"][0]["document"], "west-1")

    def test_east_inquiry_forces_exception_then_purpose_slot(self):
        self.seed_gates()
        guard = self.brief("brief-east-guard", "guard", gate="east")
        self.assertEqual([item["gate"] for item in guard["excerpts"]], ["east", "north"])
        visitor = self.brief("brief-east-visitor", "visitor", gate="east")
        self.assertEqual([item["gate"] for item in visitor["excerpts"]], ["east", "west"])
        for result in (guard, visitor):
            self.assertLessEqual(len(result["excerpts"]), 2)

    def test_synonym_restatement_of_same_corridor_does_not_take_a_slot(self):
        self.seed_gates()
        result = self.brief("brief-dup", "guard", gate="east")
        north = [item for item in result["excerpts"] if item["gate"] == "north"]
        self.assertEqual(len(north), 1)
        # Highest notice number wins within the same gate/building/corridor lineage.
        self.assertEqual(north[0]["document"], "north-1")
        self.assertNotIn("north-2", [item["document"] for item in result["excerpts"]])

    def test_excerpts_are_verbatim_without_rewrite(self):
        self.seed_gates()
        result = self.brief("brief-verbatim", "guard", gate="east")
        originals = {
            "east-1": "原文E：东门仅保留一句例外。",
            "north-1": "原文N：北门 206 连廊停用，门岗可据此拒入。",
        }
        for excerpt in result["excerpts"]:
            self.assertEqual(excerpt["quotation"], originals[excerpt["document"]])

    def test_east_gate_without_exception_notice_is_rejected(self):
        self.seed_gates()
        self.patch("drop-east", [{"operation": "remove", "document": "east-1"}])
        # A fresh saved question is required after the edition moved.
        self.call("refine-evidence-question", {
            "file": self.sample["file"]["file"], "actor": self.sample["file"]["actor"],
            "expected_turn": 1, "change": {"visit_hour": 671}})
        body = {"file": self.sample["file"]["file"], "actor": self.sample["file"]["actor"],
                "turn": 2, "brief": "brief-no-east", "purpose": "guard", "gate": "east"}
        self.expect_error("prepare-gate-brief", body, 422, "east_exception_missing")

    def test_retry_same_question_returns_replayed_brief_without_new_row(self):
        self.seed_gates()
        first = self.brief("brief-retry", "guard", gate="east")
        second = self.brief("brief-retry", "guard", gate="east")
        self.assertTrue(second["replayed"])
        self.assertFalse(first["replayed"])
        self.assertEqual(second["proof"], first["proof"])
        self.assertEqual(second["excerpts"], first["excerpts"])
        with self.app.storage.connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM gate_briefs WHERE id='brief-retry'").fetchone()[0]
        self.assertEqual(count, 1)

    def test_issued_copy_is_readable_and_retry_does_not_create_another_copy(self):
        self.seed_gates()
        self.brief("brief-copy", "guard", gate="east")
        handoff = {"brief": "brief-copy", "actor": self.sample["file"]["actor"], "copy": "copy-1"}
        issued = self.call("issue-gate-brief-copy", handoff)
        retried = self.call("issue-gate-brief-copy", handoff)
        self.assertEqual(issued["status"], "issued")
        self.assertTrue(retried["replayed"])
        self.assertEqual(retried["receipt"], issued["receipt"])
        readback = self.call("read-gate-brief-copy", {"copy": "copy-1"})
        self.assertEqual(readback["status"], "issued")
        self.assertEqual(readback["receipt"], issued["receipt"])
        self.assertEqual([item["gate"] for item in readback["excerpts"]], ["east", "north"])
        with self.app.storage.connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM brief_copies WHERE id='copy-1'").fetchone()[0]
        self.assertEqual(count, 1)

    def test_correction_edition_blocks_new_copy_but_keeps_issued_copy_readable(self):
        self.seed_gates()
        self.brief("brief-stale", "guard", gate="east")
        handoff = {"brief": "brief-stale", "actor": self.sample["file"]["actor"], "copy": "copy-kept"}
        issued = self.call("issue-gate-brief-copy", handoff)
        correction = [gate_row("north-1", "north", 40, "原文N-corr：更正后的北门停用。",
                               notice_kind="schedule-correction", window=(686, 744))]
        self.patch("correction-edition", correction)
        # The bound turn proof is now stale: issuing another copy must fail.
        self.expect_error("issue-gate-brief-copy",
                          handoff | {"copy": "copy-new"}, 410, "brief_stale")
        # The already-issued copy keeps its destination and remains readable.
        readback = self.call("read-gate-brief-copy", {"copy": "copy-kept"})
        self.assertEqual(readback["status"], "issued")
        self.assertEqual(readback["receipt"], issued["receipt"])
        self.assertEqual([item["gate"] for item in readback["excerpts"]], ["east", "north"])

    def test_withdrawn_copy_cannot_be_reissued(self):
        self.seed_gates()
        self.brief("brief-withdraw", "guard")
        handoff = {"brief": "brief-withdraw", "actor": self.sample["file"]["actor"], "copy": "copy-off"}
        self.call("issue-gate-brief-copy", handoff)
        self.assertTrue(self.call("withdraw-gate-brief-copy", handoff)["changed"])
        self.expect_error("issue-gate-brief-copy", handoff, 410, "copy_withdrawn")

    def test_copy_identifier_cannot_cross_briefs(self):
        self.seed_gates()
        self.brief("brief-a", "guard")
        self.brief("brief-b", "visitor")
        self.call("issue-gate-brief-copy",
                  {"brief": "brief-a", "actor": self.sample["file"]["actor"], "copy": "shared-copy"})
        self.expect_error("issue-gate-brief-copy",
                          {"brief": "brief-b", "actor": self.sample["file"]["actor"], "copy": "shared-copy"},
                          409, "copy_conflict")

    def test_unknown_purpose_and_gate_are_rejected(self):
        self.seed_gates()
        base = {"file": self.sample["file"]["file"], "actor": self.sample["file"]["actor"], "turn": 1}
        self.expect_error("prepare-gate-brief", base | {"brief": "x1", "purpose": "other"},
                          422, "invalid_action_input")
        self.expect_error("prepare-gate-brief",
                          base | {"brief": "x2", "purpose": "guard", "gate": "south"},
                          422, "invalid_action_input")

    def test_records_without_gate_label_keep_legacy_behaviour(self):
        # Existing fixtures carry no gate field and must still validate and search.
        self.seed()
        found = self.find()
        self.assertEqual(found["decision"]["state"], "closure_notice_found")
        with self.app.storage.connection() as conn:
            row = conn.execute("SELECT record FROM document_revisions WHERE document='bulletin-1'").fetchone()
        import json
        self.assertIsNone(json.loads(row["record"])["gate"])

    def test_brief_without_any_gate_notice_is_unavailable(self):
        self.seed()  # only legacy, gate-less bulletins
        self.open_file()
        self.expect_error(
            "prepare-gate-brief",
            {"file": self.sample["file"]["file"], "actor": self.sample["file"]["actor"],
             "turn": 1, "brief": "brief-empty", "purpose": "guard"},
            409, "brief_unavailable")

    def test_brief_requires_a_saved_turn(self):
        self.seed_gates()
        body = {"file": self.sample["file"]["file"], "actor": self.sample["file"]["actor"],
                "turn": 99, "brief": "brief-missing-turn", "purpose": "guard"}
        self.expect_error("prepare-gate-brief", body, 404, "question_unknown")

    def test_only_the_owning_reader_can_issue_and_read_a_copy(self):
        self.seed_gates()
        self.brief("brief-owner", "guard")
        handoff = {"brief": "brief-owner", "actor": "stranger", "copy": "copy-x"}
        self.expect_error("issue-gate-brief-copy", handoff, 404, "brief_unknown")
        self.expect_error("read-gate-brief-copy", {"copy": "does-not-exist"}, 404, "copy_unknown")

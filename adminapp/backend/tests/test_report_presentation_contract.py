import unittest

from backend.core.report_presentation_contract import (
    DEFAULT_LIMITS, FIGURE_ORDER, MissingConfirmation, MissingItem, Owner,
    ParsedReport, SourceValue, owner_from_authenticated_user, queue_position,
    require_confirmation, require_owner,
)


class ReportPresentationContractTests(unittest.TestCase):
    def test_all_supported_users_without_admin_role(self):
        for user_type in ("admin", "user", "customer"):
            with self.subTest(user_type=user_type):
                self.assertEqual(
                    owner_from_authenticated_user({
                        "user_type": user_type, "acct_uuid": "account-1",
                        "admin_role": False,
                    }), Owner(user_type, "account-1"),
                )

    def test_platform_unknown_and_anonymous_rejected(self):
        for user in ({}, {"user_type": "platform_admin", "acct_uuid": "platform_admin"},
                     {"user_type": "unknown", "acct_uuid": "account-1"},
                     {"user_type": "user", "acct_uuid": ""}):
            with self.subTest(user=user), self.assertRaises(PermissionError):
                owner_from_authenticated_user(user)

    def test_admin_has_no_owner_bypass(self):
        with self.assertRaises(PermissionError):
            require_owner({"user_type": "admin", "acct_uuid": "admin"},
                          Owner("customer", "account-1"))

    def test_identity_includes_user_type(self):
        with self.assertRaises(PermissionError):
            require_owner({"user_type": "user", "acct_uuid": "same"},
                          Owner("customer", "same"))

    def test_owner_allowed(self):
        require_owner({"user_type": "customer", "acct_uuid": "account-1"},
                      Owner("customer", "account-1"))

    def test_source_text_is_not_calculated_or_validated(self):
        for text in ("99%(3/0)", "2026/99/99", "-5", "文字", "0", ""):
            self.assertEqual(SourceValue(text).text, text)
        self.assertIsNone(SourceValue(None).text)

    def test_complete_report_needs_no_confirmation(self):
        require_confirmation(ParsedReport("source", "revision", {}, ()), None)

    def test_missing_requires_exact_accepted_confirmation(self):
        missing = (MissingItem("figure.7", "not_found"),)
        report = ParsedReport("source", "revision", {}, missing)
        require_confirmation(report, MissingConfirmation("source", "revision", missing, True))
        invalid = (
            None,
            MissingConfirmation("source", "revision", missing, False),
            MissingConfirmation("changed", "revision", missing, True),
            MissingConfirmation("source", "changed", missing, True),
            MissingConfirmation("source", "revision", (), True),
        )
        for confirmation in invalid:
            with self.subTest(confirmation=confirmation), self.assertRaises(ValueError):
                require_confirmation(report, confirmation)

    def test_unknown_contract_rejected(self):
        with self.assertRaises(ValueError):
            require_confirmation(ParsedReport("source", "revision", {}, (), 2), None)

    def test_queue_only_contains_runnable_waiting_jobs(self):
        self.assertEqual(queue_position("second", ("first", "second")), 2)
        self.assertEqual(queue_position("second", ("second",)), 1)
        self.assertIsNone(queue_position("running", ("second",)))
        self.assertIsNone(queue_position("awaiting_confirmation", ("second",)))
        self.assertEqual(queue_position("confirmed", ("second", "confirmed")), 2)

    def test_duplicate_queue_rejected(self):
        with self.assertRaises(ValueError):
            queue_position("same", ("same", "same"))

    def test_limits_and_figure_mapping(self):
        self.assertEqual(DEFAULT_LIMITS.running_jobs, 1)
        self.assertEqual(DEFAULT_LIMITS.artifact_seconds, 86400)
        self.assertTrue(all(value > 0 for value in vars(DEFAULT_LIMITS).values()))
        self.assertEqual(FIGURE_ORDER, (7, 8, 9, 1, 2, 3, 4, 5, 6, 10, 11, 12))
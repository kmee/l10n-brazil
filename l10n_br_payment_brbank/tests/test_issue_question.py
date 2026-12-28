# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from lxml import etree

from odoo.tests import tagged

from .common import BrbankTransactionCase


@tagged("post_install", "-at_install")
class TestIssueQuestion(BrbankTransactionCase):
    def _ask(self, invoice):
        """Confirm `invoice` the way the form's Confirm button does."""
        action = invoice.with_context(brbank_ask_on_post=True).action_post()
        return self.env["l10n_br.boleto.post.question"].browse(action["res_id"])

    def test_without_the_question_posting_issues_as_today(self):
        invoice = self._create_invoice()
        self.assertEqual(len(self._brbank_txs(invoice)), 3)

    def test_question_is_asked_before_posting(self):
        self.payment_mode.brbank_ask_before_issue = True
        invoice = self._create_invoice(post=False)
        action = invoice.with_context(brbank_ask_on_post=True).action_post()
        self.assertEqual(action["res_model"], "l10n_br.boleto.post.question")
        self.assertEqual(invoice.state, "draft")
        question = self.env["l10n_br.boleto.post.question"].browse(action["res_id"])
        self.assertEqual(question.move_ids, invoice)
        self.assertEqual(question.installment_count, 3)

    def test_post_without_boletos_then_generate_later(self):
        self.payment_mode.brbank_ask_before_issue = True
        invoice = self._create_invoice(post=False)
        self._ask(invoice).action_post_only()
        self.assertEqual(invoice.state, "posted")
        self.assertFalse(self._brbank_txs(invoice))
        self.assertTrue(invoice.brbank_can_generate_boletos)
        result = invoice.action_brbank_generate_boletos()
        self.assertEqual(result["tag"], "display_notification")
        self.assertIn("3 boletos issued.", result["params"]["message"])
        self.assertEqual(len(self._brbank_txs(invoice)), 3)
        self.assertFalse(invoice.brbank_can_generate_boletos)

    def test_post_and_issue(self):
        self.payment_mode.brbank_ask_before_issue = True
        invoice = self._create_invoice(post=False)
        self._ask(invoice).action_post_and_issue()
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(len(self._brbank_txs(invoice)), 3)
        self.assertFalse(invoice.brbank_can_generate_boletos)

    def test_posting_by_code_does_not_issue_when_asking(self):
        self.payment_mode.brbank_ask_before_issue = True
        invoice = self._create_invoice(post=False)
        invoice._post()
        self.assertFalse(self._brbank_txs(invoice))

    def test_action_post_from_code_posts_without_boletos_when_asking(self):
        """Callers other than the form (sale, automations) get the invoice
        posted, not the question; the boletos wait for the button."""
        self.payment_mode.brbank_ask_before_issue = True
        invoice = self._create_invoice(post=False)
        self.assertFalse(invoice.action_post())
        self.assertEqual(invoice.state, "posted")
        self.assertFalse(self._brbank_txs(invoice))
        self.assertTrue(invoice.brbank_can_generate_boletos)

    def test_no_question_without_the_option(self):
        invoice = self._create_invoice(post=False)
        self.assertFalse(invoice.with_context(brbank_ask_on_post=True).action_post())
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(len(self._brbank_txs(invoice)), 3)

    def test_confirm_buttons_ask(self):
        arch = self.env["account.move"].get_view(
            self.env.ref("account.view_move_form").id
        )["arch"]
        buttons = etree.fromstring(arch).xpath("//header/button[@name='action_post']")
        self.assertTrue(buttons)
        for button in buttons:
            self.assertIn("brbank_ask_on_post", button.get("context"))
            self.assertIn("validate_analytic", button.get("context"))

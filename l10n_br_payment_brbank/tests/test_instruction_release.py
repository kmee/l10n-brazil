# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import json
import re
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from brbank import StatusCanonico, TipoInstrucao
from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import BrbankTransactionCase, in_days

APPROVER_GROUP = "l10n_br_payment_brbank.group_brbank_instruction_approver"


@tagged("post_install", "-at_install")
class TestInstructionRelease(BrbankTransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.approver = new_test_user(
            cls.env,
            login="brbank_approver",
            groups="account.group_account_invoice,"
            "l10n_br_payment_brbank.group_brbank_instruction_approver",
        )
        cls.billing_user = new_test_user(
            cls.env,
            login="brbank_billing",
            groups="account.group_account_invoice",
        )

    def _set_mode(self, mode, **values):
        self.payment_mode.write(dict(values, brbank_instruction_send_mode=mode))

    def _held_write_offs(self, created):
        """The write-offs held by a payment in cash, created at `created` (UTC)."""
        self.env.company.partner_id.tz = "America/Sao_Paulo"  # UTC-3
        invoice = self._create_invoice()
        self._pay_in_cash(invoice)
        held = self._brbank_txs(invoice).brbank_instruction_ids
        self.assertEqual(held.mapped("state"), ["held"] * 3)
        # create_date is not writable through the ORM.
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE l10n_br_boleto_instruction SET create_date = %s WHERE id IN %s",
            (created, tuple(held.ids)),
        )
        held.invalidate_recordset(["create_date"])
        return held

    def test_send_mode_defaults_to_automatic(self):
        mode = self.payment_mode.copy()
        self.assertEqual(mode.brbank_instruction_send_mode, "auto")
        self.assertEqual(mode.brbank_release_time, 18.0)
        self.assertEqual(mode.brbank_reminder_minutes, 60)
        self.assertFalse(mode.brbank_ask_before_issue)

    def test_release_cutoff_is_in_the_company_timezone(self):
        self.env.company.partner_id.tz = "America/Sao_Paulo"  # UTC-3
        self._set_mode("daily", brbank_release_time=18.5)
        cutoff = self.payment_mode._brbank_release_cutoff(datetime(2026, 12, 22, 12, 0))
        self.assertEqual(cutoff, datetime(2026, 12, 22, 21, 30))

    def test_release_settings_are_checked(self):
        with self.assertRaises(ValidationError):
            self._set_mode("daily", brbank_release_time=24.0)
        with self.assertRaises(ValidationError):
            self._set_mode("daily", brbank_reminder_minutes=2)

    def test_admin_approves_instructions(self):
        self.assertTrue(
            self.env.ref("base.user_admin").has_group(
                "l10n_br_payment_brbank.group_brbank_instruction_approver"
            )
        )

    def test_automatic_mode_sends_as_today(self):
        invoice = self._create_invoice()
        self._pay_in_cash(invoice)
        queued = self._queued()
        self.assertTrue(queued)
        self.assertEqual(set(queued.mapped("state")), {"draft"})

    def test_daily_mode_holds_the_write_off(self):
        self._set_mode("daily")
        invoice = self._create_invoice()
        txs = self._brbank_txs(invoice)
        self._pay_in_cash(invoice)
        held = txs.brbank_instruction_ids
        self.assertEqual(held.mapped("state"), ["held"] * 3)
        self.assertEqual(held.mapped("payment_mode_id"), self.payment_mode)
        self.env["payment.transaction"]._cron_brbank_reconcile()
        self.assertEqual(held.mapped("state"), ["held"] * 3)
        self.assertFalse(self._calls("baixar"))

    def test_approval_mode_holds_the_rebate(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        self._pay_in_cash(invoice, amount=100.0)
        rebate = self._brbank_txs(invoice)[0].brbank_instruction_ids
        self.assertEqual((rebate.command, rebate.state), ("abatimento", "held"))

    def test_second_partial_payment_with_held_rebate_queues_nothing(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        self._pay_in_cash(invoice, amount=100.0)
        self._pay_in_cash(invoice, amount=50.0)
        tx = self._brbank_txs(invoice)[0]
        self.assertEqual(len(tx.brbank_instruction_ids), 1)

    def test_held_write_off_frees_the_installment_for_a_new_boleto(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        old = self._brbank_txs(invoice)
        invoice.button_draft()
        self.assertEqual(old.brbank_instruction_ids.mapped("state"), ["held"] * 3)
        invoice.action_post()
        self.assertEqual(len(self._brbank_txs(invoice) - old), 3)

    def test_instruction_without_payment_mode_is_automatic(self):
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        invoice.sudo().write({"payment_mode_id": False})
        instruction = self.env["l10n_br.boleto.instruction"].create(
            {"transaction_id": tx.id, "command": "baixa"}
        )
        self.assertEqual(instruction._brbank_send_mode(), "auto")

    def test_held_write_off_blocks_a_duplicate(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        invoice.button_draft()
        txs = self._brbank_txs(invoice)
        txs._brbank_queue_write_off("again")
        self.assertEqual(len(txs.brbank_instruction_ids), 3)

    def test_approver_releases_held_instructions(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        txs = self._brbank_txs(invoice)
        self._pay_in_cash(invoice)
        held = txs.brbank_instruction_ids
        held.with_user(self.approver).action_release()
        self.assertEqual(held.mapped("state"), ["done"] * 3)
        self.assertEqual(held.decided_by_id, self.approver)
        self.assertEqual(len(self._calls("baixar")), 3)

    def test_billing_user_cannot_release(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        self._pay_in_cash(invoice)
        held = self._brbank_txs(invoice).brbank_instruction_ids
        with self.assertRaises(AccessError):
            held.with_user(self.billing_user).action_release()
        with self.assertRaises(AccessError):
            held.with_user(self.billing_user).action_refuse()
        with self.assertRaises(AccessError):
            held.with_user(self.billing_user).write({"state": "draft"})
        with self.assertRaises(AccessError):
            held.with_user(self.billing_user).write({"state": "refused"})
        self.assertEqual(held.mapped("state"), ["held"] * 3)

    def test_refused_write_off_keeps_the_boleto_live(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        self._pay_in_cash(invoice, amount=300.0)
        write_off = tx.brbank_instruction_ids
        write_off.with_user(self.approver).action_refuse()
        self.assertEqual(write_off.state, "refused")
        self.assertEqual(tx.state, "authorized")
        self.assertTrue(invoice.reconciled_payment_ids)  # the reconciliation stays
        self.assertFalse(tx._brbank_pending_write_off())
        self.assertIn("was refused by", invoice.message_ids[0].body)
        self.assertTrue(
            invoice.activity_ids.filtered(
                lambda a: a.summary == "Boleto instruction refused"
            )
        )
        self.env["payment.transaction"]._cron_brbank_reconcile()
        self.assertEqual(write_off.state, "refused")

    def test_release_of_a_write_off_paid_meanwhile_is_not_needed(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        self._pay_in_cash(invoice, amount=300.0)
        self._set_bank_status(tx, StatusCanonico.LIQUIDADO, Decimal("300.00"))
        tx.brbank_instruction_ids.with_user(self.approver).action_release()
        self.assertEqual(tx.brbank_instruction_ids.state, "cancel")
        self.assertFalse(self._calls("baixar"))

    def test_billing_user_extension_is_held(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        line = tx.move_line_id.with_user(self.billing_user)
        wizard = self._wizard(line, "prorrogacao", new_due_date=in_days(120))
        result = wizard.action_confirm()
        instruction = tx.brbank_instruction_ids
        self.assertEqual(instruction.state, "held")
        self.assertTrue(instruction.idempotency_key)
        self.assertEqual(result["params"]["type"], "info")
        self.assertIn("waits for an approver", result["params"]["message"])
        self.assertFalse(self._calls("instrucao"))
        instruction.with_user(self.approver).action_release()
        self.assertEqual(instruction.state, "done")

    def test_approver_extension_goes_now(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        line = tx.move_line_id.with_user(self.approver)
        self._wizard(line, "prorrogacao", new_due_date=in_days(120)).action_confirm()
        self.assertEqual(tx.brbank_instruction_ids.state, "done")

    def test_billing_user_write_off_button_is_held(self):
        self._set_mode("daily")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        tx.with_user(self.billing_user).action_brbank_write_off()
        self.assertEqual(tx.brbank_instruction_ids.state, "held")
        self.assertTrue(tx._brbank_pending_write_off())
        self.assertFalse(self._calls("baixar"))

    def test_approver_write_off_button_goes_now(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        tx.with_user(self.approver).action_brbank_write_off()
        self.assertEqual(tx.brbank_instruction_ids.state, "done")
        self.assertEqual(len(self._calls("baixar")), 1)

    def test_billing_user_cannot_reissue_in_approval_mode(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        line = tx.move_line_id.with_user(self.billing_user)
        wizard = self._wizard(line, "reemissao", new_due_date=in_days(40))
        with self.assertRaisesRegex(UserError, "Only an approver"):
            wizard.action_confirm()
        self.assertEqual(len(self._brbank_txs(invoice)), 3)
        self.assertFalse(tx.brbank_instruction_ids)

    def test_approver_reissues_in_daily_mode(self):
        self._set_mode("daily")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        line = tx.move_line_id.with_user(self.approver)
        self._wizard(line, "reemissao", new_due_date=in_days(40)).action_confirm()
        self.assertEqual(tx.brbank_instruction_ids.state, "done")
        self.assertEqual(len(self._brbank_txs(invoice)), 4)

    def test_second_request_of_a_held_command_is_refused(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        line = tx.move_line_id.with_user(self.billing_user)
        self._wizard(line, "prorrogacao", new_due_date=in_days(120)).action_confirm()
        for user in (self.billing_user, self.approver):
            wizard = self._wizard(
                tx.move_line_id.with_user(user),
                "prorrogacao",
                new_due_date=in_days(130),
            )
            # assertRaises (unlike assertRaisesRegex) rolls the new record back.
            with self.assertRaises(UserError) as refused:
                wizard.action_confirm()
            self.assertIn("already has a Due date extension", str(refused.exception))
        self.assertEqual(tx.brbank_instruction_ids.mapped("state"), ["held"])
        self.assertFalse(self._calls("instrucao"))

    def test_release_sends_the_oldest_first(self):
        self.provider.brbank_rebate_account_id = self.env["account.account"].create(
            {"name": "Abatimentos", "code": "399001", "account_type": "expense"}
        )
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        line = tx.move_line_id.with_user(self.billing_user)
        self._wizard(line, "prorrogacao", new_due_date=in_days(120)).action_confirm()
        self._wizard(line, "abatimento", amount=10.0).action_confirm()
        # Newest first, as the list shows and selects them.
        held = tx.brbank_instruction_ids.sorted("id", reverse=True)
        self.assertEqual(held.mapped("command"), ["abatimento", "prorrogacao"])
        held.with_user(self.approver).action_release()
        self.assertEqual(
            [call[1] for call in self._calls("instrucao")],
            [TipoInstrucao.PRORROGACAO.value, TipoInstrucao.ABATIMENTO.value],
        )

    def test_end_of_day_releases_the_held_instructions(self):
        self._set_mode("daily", brbank_release_time=18.0)
        held = self._held_write_offs(created=datetime(2026, 12, 22, 15, 0))
        Instruction = self.env["l10n_br.boleto.instruction"]
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 20, 55))
        self.assertEqual(held.mapped("state"), ["held"] * 3)
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 21, 5))
        self.assertEqual(held.mapped("state"), ["done"] * 3)
        self.assertEqual(held.decided_by_id, self.env.user)
        self.assertEqual(len(self._calls("baixar")), 3)
        for instruction in held:
            self.assertIn("Sent at the end of the day.", instruction.result_message)

    def test_instruction_after_the_cutoff_waits_for_tomorrow(self):
        self._set_mode("daily", brbank_release_time=18.0)
        held = self._held_write_offs(created=datetime(2026, 12, 22, 21, 5))
        Instruction = self.env["l10n_br.boleto.instruction"]
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 21, 10))
        self.assertEqual(held.mapped("state"), ["held"] * 3)
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 23, 21, 1))
        self.assertEqual(held.mapped("state"), ["done"] * 3)

    def test_approval_mode_is_never_released_by_the_cron(self):
        self._set_mode("approval")
        held = self._held_write_offs(created=datetime(2026, 12, 22, 15, 0))
        self.env["l10n_br.boleto.instruction"]._cron_brbank_held_instructions(
            now=datetime(2026, 12, 23, 23, 0)
        )
        self.assertEqual(held.mapped("state"), ["held"] * 3)

    def test_cron_releases_as_a_user_who_is_not_an_approver(self):
        self._set_mode("daily", brbank_release_time=18.0)
        held = self._held_write_offs(created=datetime(2026, 12, 22, 15, 0))
        self.env["l10n_br.boleto.instruction"].with_user(
            self.billing_user
        )._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 21, 5))
        self.assertEqual(held.mapped("state"), ["done"] * 3)
        self.assertEqual(held.decided_by_id, self.billing_user)

    def test_approvers_are_reminded_every_interval(self):
        self._set_mode("daily", brbank_reminder_minutes=60)
        self._held_write_offs(created=datetime(2026, 12, 22, 12, 0))
        Instruction = self.env["l10n_br.boleto.instruction"]

        def notes():
            # The bus writes its notifications just before the commit.
            self.env.cr.precommit.run()
            return self.env["bus.bus"].search_count(
                [("message", "like", "go to the bank today")]
            )

        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 13, 0))
        first = notes()
        self.assertGreaterEqual(first, 1)
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 13, 30))
        self.assertEqual(notes(), first)
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 14, 0))
        self.assertGreater(notes(), first)
        self.assertEqual(
            self.payment_mode.brbank_last_reminder, datetime(2026, 12, 22, 14, 0)
        )

    def test_approvers_are_reminded_in_the_approval_mode(self):
        self._set_mode("approval", brbank_reminder_minutes=60)
        held = self._held_write_offs(created=datetime(2026, 12, 22, 12, 0))
        Instruction = self.env["l10n_br.boleto.instruction"]

        def notes(user):
            # The bus writes its notifications just before the commit.
            self.env.cr.precommit.run()
            return self.env["bus.bus"].search_count(
                [
                    ("message", "like", "3 boleto instructions wait for an approver"),
                    ("channel", "like", f'"res.partner",{user.partner_id.id}]'),
                ]
            )

        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 13, 0))
        self.assertEqual(notes(self.approver), 1)
        self.assertEqual(notes(self.billing_user), 0)
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 13, 30))
        self.assertEqual(notes(self.approver), 1)
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 14, 0))
        self.assertEqual(notes(self.approver), 2)
        # Reminded, never sent.
        self.assertEqual(held.mapped("state"), ["held"] * 3)
        held.with_user(self.approver).action_refuse()
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 16, 0))
        self.assertEqual(notes(self.approver), 2)

    def test_reminder_interval_shows_in_the_held_modes(self):
        arch = self.env["account.payment.mode"].get_view(view_type="form")["arch"]
        node = etree.fromstring(arch).xpath("//field[@name='brbank_reminder_minutes']")
        self.assertEqual(
            node[0].get("invisible"), "brbank_instruction_send_mode == 'auto'"
        )

    def test_cutoff_missed_before_midnight_is_released_the_next_run(self):
        # 23:59 local (UTC-3) = 02:59 UTC of the next day.
        self._set_mode("daily", brbank_release_time=23.98)
        held = self._held_write_offs(created=datetime(2026, 12, 22, 15, 0))
        Instruction = self.env["l10n_br.boleto.instruction"]
        # 23:55 local, before the cutoff.
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 23, 2, 55))
        self.assertEqual(held.mapped("state"), ["held"] * 3)
        # 00:00 local of the next day: no run fell between the cutoff and midnight.
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 23, 3, 0))
        self.assertEqual(held.mapped("state"), ["done"] * 3)

    def test_held_instructions_are_announced_once_per_transaction(self):
        self._set_mode("daily")
        invoice = self._create_invoice()
        self._pay_in_cash(invoice)
        held = self._brbank_txs(invoice).brbank_instruction_ids
        self.env.cr.precommit.run()
        sent = self.env["bus.bus"].search(
            [("message", "like", "l10n_br_payment_brbank.instructions_held")]
        )
        self.assertEqual(len(sent), 1)
        self.assertEqual(
            sorted(json.loads(sent.message)["payload"]["instruction_ids"]),
            sorted(held.ids),
        )

    def test_review_wizard_releases_for_an_approver(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        self._pay_in_cash(invoice)
        held = self._brbank_txs(invoice).brbank_instruction_ids
        review = (
            self.env["l10n_br.boleto.instruction.review"]
            .with_user(self.approver)
            .create({"instruction_ids": [Command.set(held.ids)]})
        )
        self.assertTrue(review.can_decide)
        review.action_release()
        self.assertEqual(held.mapped("state"), ["done"] * 3)

    # === FINAL REVIEW FIXES === #

    def _billing_write_off(self, mode="daily"):
        """A write-off held by the Write off button of a billing user."""
        self._set_mode(mode)
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        tx.with_user(self.billing_user).action_brbank_write_off()
        self.assertEqual(tx.brbank_instruction_ids.state, "held")
        return invoice, tx

    def test_held_write_off_hides_generate_boletos(self):
        invoice, tx = self._billing_write_off()
        invoice = invoice.with_user(self.billing_user)
        invoice.invalidate_recordset(["brbank_can_generate_boletos"])
        self.assertFalse(invoice.brbank_can_generate_boletos)

    def test_generate_boletos_refuses_behind_a_held_write_off(self):
        invoice, tx = self._billing_write_off()
        with self.assertRaisesRegex(
            UserError,
            re.escape(f"The boleto {tx.reference} waits for its write-off"),
        ):
            invoice.with_user(self.billing_user).action_brbank_generate_boletos()
        self.assertEqual(len(self._brbank_txs(invoice)), 3)

    def test_approver_group_is_granted_on_its_own(self):
        group = self.env.ref(APPROVER_GROUP)
        self.assertNotEqual(
            group.category_id,
            self.env.ref("base.module_category_accounting_accounting"),
        )
        self.assertIn(self.env.ref("account.group_account_invoice"), group.implied_ids)
        # A field of its own in the user form, not a choice of the Invoicing role.
        fields = [
            (kind, groups)
            for _app, kind, groups, _section in self.env[
                "res.groups"
            ].get_groups_by_application()
            if group in groups
        ]
        self.assertEqual(fields, [("selection", group)])

    def test_billing_user_cannot_send_in_approval_mode(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        Instruction = self.env["l10n_br.boleto.instruction"]
        draft = Instruction.create({"transaction_id": tx.id, "command": "baixa"})
        with self.assertRaises(AccessError):
            draft.with_user(self.billing_user).action_send()
        stopped = Instruction.create(
            {
                "transaction_id": tx.id,
                "command": "baixa",
                "state": "error",
                "credential_refusals": 3,
            }
        )
        with self.assertRaises(AccessError):
            stopped.with_user(self.billing_user).action_send_again()
        self.assertEqual((draft.state, stopped.state), ("draft", "error"))
        self.assertFalse(self._calls("baixar"))

    def test_billing_user_cannot_put_a_refused_instruction_back(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        self._pay_in_cash(invoice, amount=300.0)
        write_off = tx.brbank_instruction_ids
        write_off.with_user(self.approver).action_refuse()
        with self.assertRaises(AccessError):
            write_off.with_user(self.billing_user).write({"state": "draft"})
        self.assertEqual(write_off.state, "refused")

    def test_billing_user_cannot_edit_a_held_instruction(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        self._pay_in_cash(invoice, amount=100.0)
        rebate = self._brbank_txs(invoice)[0].brbank_instruction_ids
        self.assertEqual(rebate.state, "held")
        for values in (
            {"amount": 50.0},
            {"command": "baixa"},
            {"idempotency_key": "other"},
        ):
            with self.assertRaises(AccessError):
                rebate.with_user(self.billing_user).write(values)
        self.assertEqual(rebate.amount, 100.0)
        # What does not decide anything stays writable.
        rebate.with_user(self.billing_user).write({"result_message": "Seen"})

    def test_billing_user_cannot_create_a_decided_instruction(self):
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        Instruction = self.env["l10n_br.boleto.instruction"].with_user(
            self.billing_user
        )
        for values in (
            {"state": "held"},
            {"state": "done"},
            {"decided_by_id": self.billing_user.id},
            {"decided_on": datetime(2026, 12, 22, 12, 0)},
        ):
            with self.assertRaises(AccessError):
                Instruction.create(dict(values, transaction_id=tx.id, command="baixa"))

    # The reconciliation cron sends every draft that has an idempotency key: outside
    # the automatic mode, only an approver (or the module) puts one there.

    def _assert_nothing_reaches_the_bank(self):
        self.env["payment.transaction"]._cron_brbank_reconcile()
        self.assertFalse(self._calls("baixar") + self._calls("instrucao"))

    def test_billing_user_cannot_create_a_queued_instruction(self):
        self._set_mode("approval")
        tx = self._brbank_txs(self._create_invoice())[0]
        Instruction = self.env["l10n_br.boleto.instruction"].with_user(
            self.billing_user
        )
        values = {"transaction_id": tx.id, "command": "baixa"}
        with self.assertRaises(AccessError):
            Instruction.create(dict(values, idempotency_key="by-rpc"))
        with self.assertRaises(AccessError):
            Instruction.with_context(default_idempotency_key="by-rpc").create(values)
        self._assert_nothing_reaches_the_bank()

    def test_billing_user_cannot_decide_by_context_defaults(self):
        self._set_mode("approval")
        tx = self._brbank_txs(self._create_invoice())[0]
        Instruction = self.env["l10n_br.boleto.instruction"].with_user(
            self.billing_user
        )
        for defaults in (
            {"default_state": "done"},
            {"default_decided_by_id": self.approver.id},
            {"default_decided_on": datetime(2026, 12, 22, 12, 0)},
        ):
            with self.assertRaises(AccessError):
                Instruction.with_context(**defaults).create(
                    {"transaction_id": tx.id, "command": "baixa"}
                )

    def test_billing_user_cannot_queue_a_draft(self):
        self._set_mode("approval")
        tx = self._brbank_txs(self._create_invoice())[0]
        draft = (
            self.env["l10n_br.boleto.instruction"]
            .with_user(self.billing_user)
            .create({"transaction_id": tx.id, "command": "baixa"})
        )
        with self.assertRaises(AccessError):
            draft.write({"idempotency_key": "by-rpc"})
        self._assert_nothing_reaches_the_bank()
        self.assertEqual(draft.state, "draft")

    def test_billing_user_cannot_put_a_finished_instruction_back(self):
        self._set_mode("approval")
        tx = self._brbank_txs(self._create_invoice())[0]
        for state in ("error", "rejected", "cancel"):
            instruction = self.env["l10n_br.boleto.instruction"].create(
                {
                    "transaction_id": tx.id,
                    "command": "baixa",
                    "state": state,
                    "idempotency_key": f"finished-{state}",
                }
            )
            with self.assertRaises(AccessError):
                instruction.with_user(self.billing_user).write({"state": "draft"})
            self.assertEqual(instruction.state, state)
        self._assert_nothing_reaches_the_bank()

    def test_billing_user_cannot_edit_an_approved_instruction_in_the_queue(self):
        self._set_mode("approval")
        tx = self._brbank_txs(self._create_invoice())[0]
        # Approved, and left in the queue by an unavailable bank.
        queued = self.env["l10n_br.boleto.instruction"].create(
            {
                "transaction_id": tx.id,
                "command": "abatimento",
                "amount": 10.0,
                "idempotency_key": "approved",
            }
        )
        for values in (
            {"amount": 200.0},
            {"command": "baixa"},
            {"paid_by_other_means": True},
        ):
            with self.assertRaises(AccessError):
                queued.with_user(self.billing_user).write(values)
        self.assertEqual((queued.command, queued.amount), ("abatimento", 10.0))

    def test_billing_user_cannot_choose_the_payment_mode_of_an_instruction(self):
        automatic = self.payment_mode.copy()
        self._set_mode("approval")
        tx = self._brbank_txs(self._create_invoice())[0]
        Instruction = self.env["l10n_br.boleto.instruction"].with_user(
            self.billing_user
        )
        values = {"transaction_id": tx.id, "command": "baixa"}
        draft = Instruction.create(values)
        for mode_id in (automatic.id, False):
            with self.assertRaises(AccessError):
                draft.write({"payment_mode_id": mode_id})
            # At the creation the value is ignored: the mode is the invoice's.
            created = Instruction.create(dict(values, payment_mode_id=mode_id))
            created |= Instruction.with_context(default_payment_mode_id=mode_id).create(
                values
            )
            self.assertEqual(created.payment_mode_id, self.payment_mode)
        self.assertEqual(draft.payment_mode_id, self.payment_mode)

    def test_billing_user_cannot_move_a_queued_instruction_to_a_held_mode(self):
        automatic_tx = self._brbank_txs(self._create_invoice())[0]
        self.payment_mode = self.payment_mode.copy()
        self._set_mode("approval")
        tx = self._brbank_txs(self._create_invoice())[0]
        queued = self.env["l10n_br.boleto.instruction"].create(
            {
                "transaction_id": automatic_tx.id,
                "command": "baixa",
                "idempotency_key": "automatic",
            }
        )
        with self.assertRaises(AccessError):
            queued.with_user(self.billing_user).write({"transaction_id": tx.id})
        self.assertEqual(queued.transaction_id, automatic_tx)

    # The instructions follow the payment mode of the invoice: with an open boleto,
    # only an approver moves the invoice to a mode with less control.

    def _mode_of(self, send_mode):
        mode = self.payment_mode.copy()
        mode.brbank_instruction_send_mode = send_mode
        return mode

    def test_billing_user_cannot_loosen_the_mode_of_an_invoice_with_boleto(self):
        for current, looser in (
            ("approval", self._mode_of("auto")),
            ("approval", self._mode_of("daily")),
            ("approval", self.env["account.payment.mode"]),
            ("daily", self._mode_of("auto")),
        ):
            with self.subTest(current=current, looser=looser.name):
                self._set_mode(current)
                invoice = self._create_invoice()
                with self.assertRaises(AccessError):
                    invoice.with_user(self.billing_user).write(
                        {"payment_mode_id": looser.id}
                    )
                self.assertEqual(invoice.payment_mode_id, self.payment_mode)

    def test_billing_user_cannot_move_a_boleto_to_an_automatic_invoice(self):
        approval = self.payment_mode
        self.payment_mode = self._mode_of("auto")
        automatic = self._create_invoice()
        self.payment_mode = approval
        self._set_mode("approval")
        tx = self._brbank_txs(self._create_invoice())[0]
        installment = tx.move_line_id
        with self.assertRaises(AccessError):
            tx.with_user(self.billing_user).write(
                {"move_line_id": automatic.due_line_ids[0].id}
            )
        with self.assertRaises(AccessError):
            tx.with_user(self.billing_user).write(
                {
                    "move_line_id": False,
                    "invoice_ids": [Command.set(automatic.ids)],
                }
            )
        self.assertEqual(tx.move_line_id, installment)

    def test_approver_changes_the_mode_of_an_invoice_with_boleto(self):
        automatic = self._mode_of("auto")
        self._set_mode("approval")
        invoice = self._create_invoice()
        invoice.with_user(self.approver).write({"payment_mode_id": automatic.id})
        self.assertEqual(invoice.payment_mode_id, automatic)

    def test_billing_user_changes_the_mode_before_the_boletos(self):
        automatic = self._mode_of("auto")
        self._set_mode("approval")
        invoice = self._create_invoice(post=False)
        invoice.with_user(self.billing_user).write({"payment_mode_id": automatic.id})
        self.assertEqual(invoice.payment_mode_id, automatic)

    def test_billing_user_changes_the_mode_after_the_boletos_left_the_bank(self):
        automatic = self._mode_of("auto")
        self._set_mode("approval")
        invoice = self._create_invoice()
        for tx in self._brbank_txs(invoice):
            tx.with_user(self.approver).action_brbank_write_off()
        self.assertEqual(set(self._brbank_txs(invoice).mapped("state")), {"cancel"})
        invoice.with_user(self.billing_user).write({"payment_mode_id": automatic.id})
        self.assertEqual(invoice.payment_mode_id, automatic)

    def test_billing_user_moves_an_invoice_to_a_stricter_mode(self):
        strict = self._mode_of("approval")
        self._set_mode("daily")
        invoice = self._create_invoice()
        invoice.with_user(self.billing_user).write({"payment_mode_id": strict.id})
        self.assertEqual(invoice.payment_mode_id, strict)

    def test_billing_user_actions_still_hold_the_write_offs(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        invoice.with_user(self.billing_user).button_draft()
        held = self._brbank_txs(invoice).brbank_instruction_ids
        self.assertEqual(held.mapped("state"), ["held"] * 3)
        self._assert_nothing_reaches_the_bank()

    def test_billing_user_partial_payment_still_holds_the_rebate(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        self._pay_in_cash(invoice.with_user(self.billing_user), amount=100.0)
        rebate = self._brbank_txs(invoice)[0].brbank_instruction_ids
        self.assertEqual((rebate.command, rebate.state), ("abatimento", "held"))

    def test_billing_user_still_sends_in_the_automatic_mode(self):
        tx = self._brbank_txs(self._create_invoice())[0]
        tx.with_user(self.billing_user).action_brbank_write_off()
        self.assertEqual(tx.brbank_instruction_ids.state, "done")
        self.assertEqual(len(self._calls("baixar")), 1)

    def test_refused_extension_keeps_the_due_date(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        line = tx.move_line_id.with_user(self.billing_user)
        self._wizard(line, "prorrogacao", new_due_date=in_days(120)).action_confirm()
        tx.brbank_instruction_ids.with_user(self.approver).action_refuse()
        body = invoice.message_ids[0].body
        self.assertIn("The new due date", body)
        self.assertIn(f"of the boleto {tx.reference} was refused by", body)
        self.assertIn("still falls due on", body)
        self.assertNotIn("write-off", body)

    def test_refused_rebate_keeps_the_amount(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        self._pay_in_cash(invoice, amount=100.0)
        tx.brbank_instruction_ids.with_user(self.approver).action_refuse()
        body = invoice.message_ids[0].body
        self.assertIn("The rebate of", body)
        self.assertIn("the boleto still charges", body)
        self.assertNotIn("write-off", body)
        self.assertNotIn("Settle it by hand", body)

    def test_refused_write_off_behind_a_new_boleto_says_both_are_payable(self):
        self._set_mode("approval")
        invoice = self._create_invoice()
        old = self._brbank_txs(invoice)
        invoice.button_draft()
        invoice.action_post()
        new = (self._brbank_txs(invoice) - old).filtered(
            lambda t: t.move_line_id == old[0].move_line_id
        )
        self.assertTrue(new)
        old[0].brbank_instruction_ids.with_user(self.approver).action_refuse()
        body = invoice.message_ids[0].body
        self.assertIn(new.reference, body)
        self.assertIn("both boletos can be paid", body)

    def test_approver_sees_only_the_instructions_of_its_companies(self):
        self._set_mode("daily", brbank_release_time=18.0)
        held = self._held_write_offs(created=datetime(2026, 12, 22, 15, 0))
        other = self.env["res.company"].create({"name": "Other brbank company"})
        foreign = held[0]
        self.env.cr.execute(
            "UPDATE l10n_br_boleto_instruction SET company_id = %s WHERE id = %s",
            (other.id, foreign.id),
        )
        held.invalidate_recordset(["company_id"])
        Instruction = self.env["l10n_br.boleto.instruction"]
        visible = Instruction.with_user(self.approver).search([("state", "=", "held")])
        self.assertEqual(visible, held - foreign)
        Instruction._cron_brbank_held_instructions(now=datetime(2026, 12, 22, 21, 5))
        self.assertEqual(held.mapped("state"), ["done"] * 3)

    def test_duplicate_of_a_held_instruction_names_the_menu(self):
        invoice, tx = self._billing_write_off()
        with self.assertRaises(UserError) as refused:
            tx.with_user(self.billing_user).action_brbank_write_off()
        message = str(refused.exception)
        self.assertIn("Invoicing > Customers > Instructions to release", message)
        self.assertIn("ask an approver", message)

    def test_duplicate_of_a_queued_instruction_is_sent_by_odoo(self):
        invoice = self._create_invoice()
        tx = self._brbank_txs(invoice)[0]
        self._pay_in_cash(invoice)
        self.assertTrue(tx._brbank_pending_write_off())
        with self.assertRaises(UserError) as refused:
            tx.with_user(self.billing_user).action_brbank_write_off()
        message = str(refused.exception)
        self.assertIn("Odoo sends it by itself", message)
        self.assertNotIn("Instructions to release", message)

    def test_reminder_after_the_sending_time_says_tomorrow(self):
        self._set_mode("daily", brbank_release_time=18.0)
        self._held_write_offs(created=datetime(2026, 12, 22, 21, 5))
        self.env["l10n_br.boleto.instruction"]._cron_brbank_held_instructions(
            now=datetime(2026, 12, 22, 21, 10)
        )
        self.env.cr.precommit.run()
        Bus = self.env["bus.bus"]
        self.assertTrue(
            Bus.search_count([("message", "like", "go to the bank tomorrow at 18:00")])
        )
        self.assertTrue(
            Bus.search_count(
                [("message", "like", "Invoicing > Customers > Instructions to release")]
            )
        )

    def test_question_only_when_the_mode_issues_on_invoice(self):
        self.payment_mode.write(
            {"brbank_ask_before_issue": True, "generate_boletos_on_invoice": False}
        )
        invoice = self._create_invoice(post=False)
        self.assertFalse(invoice._brbank_asks_before_issue())
        self.assertFalse(invoice.with_context(brbank_ask_on_post=True).action_post())
        self.assertEqual(invoice.state, "posted")

    def test_no_generate_button_when_the_mode_does_not_issue_on_invoice(self):
        self.payment_mode.generate_boletos_on_invoice = False
        invoice = self._create_invoice()
        self.assertFalse(self._brbank_txs(invoice))
        self.assertFalse(invoice.brbank_can_generate_boletos)

    def test_question_field_follows_generate_on_invoice(self):
        arch = self.env["account.payment.mode"].get_view(view_type="form")["arch"]
        node = etree.fromstring(arch).xpath("//field[@name='brbank_ask_before_issue']")
        self.assertIn("generate_boletos_on_invoice", node[0].get("invisible") or "")

    def test_end_of_day_error_of_a_mode_does_not_stop_the_others(self):
        self._set_mode("daily", brbank_release_time=18.0)
        held = self._held_write_offs(created=datetime(2026, 12, 22, 15, 0))
        broken = self.payment_mode.copy()
        Mode = type(self.payment_mode)
        cutoff = Mode._brbank_release_cutoff

        def broken_cutoff(mode, now):
            if mode == broken:
                raise ValueError("broken mode")
            return cutoff(mode, now)

        with (
            patch.object(
                Mode, "_brbank_release_cutoff", autospec=True, side_effect=broken_cutoff
            ),
            self.assertLogs(
                "odoo.addons.l10n_br_payment_brbank.models.boleto_instruction", "ERROR"
            ),
        ):
            self.env["l10n_br.boleto.instruction"]._cron_brbank_held_instructions(
                now=datetime(2026, 12, 22, 21, 5)
            )
        self.assertEqual(held.mapped("state"), ["done"] * 3)

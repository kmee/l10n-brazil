# Copyright (C) 2022 - Engenere (<https://engenere.one>).
# @author Antônio S. Pereira Neto <neto@engenere.one>
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from datetime import date

from odoo import Command, fields
from odoo.tests.common import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged("post_install", "-at_install")
class TestReturnLog(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        cls.chart_template = "br_oca_generic"
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.event_obj = cls.env["l10n_br_cnab.return.event"]
        cls.return_log_obj = cls.env["l10n_br_cnab.return.log"]
        cls.res_partner_obj = cls.env["res.partner.bank"]
        cls.inv_line_obj = cls.env["account.move.line"]
        cls.bank_341 = cls.env.ref("l10n_br_base.res_bank_341")
        cls.company = cls.company_data["company"]
        cls.brl_currency = cls.env.ref("base.BRL")
        cls.rebate_account = cls.env["account.account"].create(
            {
                "company_ids": [Command.link(cls.company.id)],
                "code": "TEST1",
                "name": "Rebate Account",
                "account_type": "expense",
                "reconcile": False,
            }
        )
        cls.discount_account = cls.env["account.account"].create(
            {
                "company_ids": [Command.link(cls.company.id)],
                "code": "TEST2",
                "name": "Discount Account",
                "account_type": "expense",
                "reconcile": False,
            }
        )
        cls.tariff_account = cls.env["account.account"].create(
            {
                "company_ids": [Command.link(cls.company.id)],
                "code": "TEST3",
                "name": "Tariff Account",
                "account_type": "expense",
                "reconcile": False,
            }
        )
        cls.itau_bank_account = cls.res_partner_obj.create(
            {
                "acc_number": "205040",
                "bra_number": "1030",
                "bank_id": cls.bank_341.id,
                "company_id": cls.company.id,
                "partner_id": cls.company.partner_id.id,
            }
        )
        cls.bank_journal_itau = cls.env["account.journal"].create(
            {
                "name": "Itau Bank",
                "type": "bank",
                "code": "BNK_ITAU",
                "bank_account_id": cls.itau_bank_account.id,
                "bank_id": cls.bank_341.id,
                "currency_id": cls.brl_currency.id,
                "inbound_rebate_account_id": cls.rebate_account.id,
                "inbound_discount_account_id": cls.discount_account.id,
                "tariff_charge_account_id": cls.tariff_account.id,
            }
        )
        cls.invoice = cls.env["account.move"].create(
            {
                "partner_id": cls.partner_a.id,
                "move_type": "out_invoice",
                "ref": "Test Customer Invoice 1",
                "invoice_date": fields.Date.today(),
                "company_id": cls.company.id,
                "journal_id": cls.company_data["default_journal_sale"].id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": cls.product_a.id,
                            "quantity": 1.0,
                            "price_unit": 200.0,
                        },
                    )
                ],
            }
        )

    def test_move_create(self):
        self.invoice.action_post()
        return_log = self.return_log_obj.create(
            {
                "journal_id": self.bank_journal_itau.id,
                "type": "inbound",
            }
        )
        move_line_ids = self.invoice.line_ids.filtered(
            lambda line: line.account_type == "asset_receivable"
        )
        event = self.event_obj.create(
            {
                "discount_value": 10.00,
                "rebate_value": 2.00,
                "gen_liquidation_move": True,
                "payment_value": 188.00,
                "tariff_charge": 5.00,
                "real_payment_date": date(2023, 4, 1),
                "cnab_return_log_id": return_log.id,
                "move_line_ids": move_line_ids,
                "your_number": "ABCX123",
            }
        )
        event.confirm_event()
        receivable_moves = event.generated_move_id.line_ids.filtered(
            lambda line: line.account_type == "asset_receivable"
        )
        bank_accounts = (
            self.bank_journal_itau.default_account_id
            | event._get_outstanding_account("inbound")
            | event._get_outstanding_account("outbound")
        )
        bank_moves = event.generated_move_id.line_ids.filtered(
            lambda line: line.account_id in bank_accounts
        )
        rebate_moves = event.generated_move_id.line_ids.filtered(
            lambda line: line.account_id == self.rebate_account
        )
        discount_moves = event.generated_move_id.line_ids.filtered(
            lambda line: line.account_id == self.discount_account
        )
        tariff_moves = event.generated_move_id.line_ids.filtered(
            lambda line: line.account_id == self.tariff_account
        )

        def sum_balance(moves_lines):
            return sum(moves_lines.mapped("balance"))

        self.assertEqual(sum_balance(receivable_moves), -200.00)
        self.assertEqual(sum_balance(bank_moves), 183.00)
        self.assertEqual(sum_balance(rebate_moves), 2.00)
        self.assertEqual(sum_balance(discount_moves), 10.00)
        self.assertEqual(sum_balance(tariff_moves), 5.00)
        # The journal sequence names the entry, the return data goes to ref
        self.assertTrue(
            event.generated_move_id.name.startswith(self.bank_journal_itau.code)
        )
        self.assertIn("ABCX123", event.generated_move_id.ref)

    def test_tariff_move_create(self):
        self.invoice.action_post()
        return_log = self.return_log_obj.create(
            {
                "journal_id": self.bank_journal_itau.id,
                "type": "inbound",
            }
        )
        event = self.event_obj.create(
            {
                "tariff_charge": 5.00,
                "occurrence_date": date(2023, 4, 1),
                "cnab_return_log_id": return_log.id,
                "move_line_ids": self.invoice.line_ids.filtered(
                    lambda line: line.account_type == "asset_receivable"
                ),
                "your_number": "ABCX124",
            }
        )
        event.confirm_event()
        move = event.generated_move_id
        self.assertEqual(move.state, "posted")
        self.assertTrue(move.name.startswith(self.bank_journal_itau.code))
        self.assertIn("ABCX124", move.ref)


    def test_outstanding_account_from_journal(self):
        """The journal payment method line account wins over the chart one."""
        transit_account = self.env["account.account"].create(
            {
                "company_ids": [Command.link(self.company.id)],
                "code": "TEST4",
                "name": "Payments in transit",
                "account_type": "asset_current",
                "reconcile": True,
            }
        )
        self.bank_journal_itau.outbound_payment_method_line_ids.write(
            {"payment_account_id": transit_account.id}
        )
        return_log = self.return_log_obj.create(
            {"journal_id": self.bank_journal_itau.id, "type": "outbound"}
        )
        event = self.event_obj.create({"cnab_return_log_id": return_log.id})
        self.assertEqual(event._get_outstanding_account("outbound"), transit_account)
        self.assertNotEqual(event._get_outstanding_account("inbound"), transit_account)

    def test_outbound_liquidation_sets_cnab_state_done(self):
        """A paid vendor line leaves the 'exported' state after the return."""
        bill = self.env["account.move"].create(
            {
                "partner_id": self.partner_a.id,
                "move_type": "in_invoice",
                "invoice_date": fields.Date.today(),
                "company_id": self.company.id,
                "journal_id": self.company_data["default_journal_purchase"].id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": self.product_a.id,
                            "quantity": 1.0,
                            "price_unit": 300.0,
                        }
                    )
                ],
            }
        )
        bill.action_post()
        payable_line = bill.line_ids.filtered(
            lambda line: line.account_type == "liability_payable"
        )
        payable_line.cnab_state = "exported"
        return_log = self.return_log_obj.create(
            {"journal_id": self.bank_journal_itau.id, "type": "outbound"}
        )
        event = self.event_obj.create(
            {
                "gen_liquidation_move": True,
                "payment_value": 300.00,
                "real_payment_date": date(2023, 4, 1),
                "cnab_return_log_id": return_log.id,
                "move_line_ids": payable_line,
                "your_number": "P00001",
            }
        )
        event.confirm_event()
        self.assertTrue(payable_line.reconciled)
        self.assertEqual(payable_line.cnab_state, "done")
        self.assertEqual(event.generated_move_id.state, "posted")

    def _confirm_outbound_event(self, vat_keep=False, **log_vals):
        if not vat_keep:
            self.partner_a.vat = "02.468.135/0001-01"
        bill = self.env["account.move"].create(
            {
                "partner_id": self.partner_a.id,
                "move_type": "in_invoice",
                "invoice_date": fields.Date.today(),
                "company_id": self.company.id,
                "journal_id": self.company_data["default_journal_purchase"].id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": self.product_a.id,
                            "quantity": 1.0,
                            "price_unit": 6000.0,
                        }
                    )
                ],
            }
        )
        bill.action_post()
        payable_line = bill.line_ids.filtered(
            lambda line: line.account_type == "liability_payable"
        )
        return_log = self.return_log_obj.create(
            {
                "journal_id": self.bank_journal_itau.id,
                "type": "outbound",
                **log_vals,
            }
        )
        event = self.event_obj.create(
            {
                "gen_liquidation_move": True,
                "payment_value": 6000.00,
                "real_payment_date": date(2023, 4, 1),
                "cnab_return_log_id": return_log.id,
                "move_line_ids": payable_line,
                "your_number": "P00248",
            }
        )
        event.confirm_event()
        return event

    def test_return_move_label_ref_and_name(self):
        """The return text goes in ref, the transit line gets a matching label
        and the journal sequence names the move."""
        event = self._confirm_outbound_event()
        move = event.generated_move_id
        self.assertNotIn("CNAB Return", move.name)
        self.assertNotIn("False", move.ref)
        self.assertIn("REF: P00248", move.ref)
        self.assertIn("205040", move.ref)
        transit = move.line_ids.filtered(
            lambda line: line.account_id == event._get_outstanding_account("outbound")
        )
        self.assertEqual(
            transit.name, f"P00248 {self.partner_a.name} 02.468.135/0001-01"
        )
        # numbered by the journal sequence, so later moves continue it
        self.assertTrue(move.name.startswith("BNK_I/"), move.name)

    def test_return_log_bank_account_fallback(self):
        """Log without bank account falls back to the journal account."""
        event = self._confirm_outbound_event(bank_account_id=False)
        self.assertEqual(event._get_return_acc_number(), "205040")
        self.assertNotIn("False", event.generated_move_id.ref)
        self.assertEqual(event._format_cnpj_cpf("52998224725"), "529.982.247-25")

    def test_transit_label_uses_document_of_the_return_file(self):
        event = self._confirm_outbound_event()
        event.partner_document = "02468135000969"
        self.assertEqual(
            event._get_transit_line_label(),
            f"P00248 {self.partner_a.name} 02.468.135/0009-69 02.468.135/0001-01",
        )

    def test_transit_label_has_head_office_cnpj(self):
        """A partner registered with a branch CNPJ: the label also carries the
        head office CNPJ, which the bank may print instead."""
        self.partner_a.vat = "02.468.135/0009-69"
        event = self._confirm_outbound_event(vat_keep=True)
        transit = event.generated_move_id.line_ids.filtered(
            lambda line: line.account_id == event._get_outstanding_account("outbound")
        )
        self.assertIn("02.468.135/0009-69", transit.name)
        self.assertIn("02.468.135/0001-01", transit.name)
        self.assertEqual(
            event._cnpj_head_office("04681357000990"), "04681357000133"
        )
        self.assertEqual(event._cnpj_head_office("123"), "")

    def test_transit_label_restores_leading_zeros_of_document(self):
        """The numeric field is parsed to int: CNPJ 02468135000969 arrives as
        2468135000969, a CPF as 11 or fewer digits."""
        event = self._confirm_outbound_event()
        normalize = event._normalize_document
        self.assertEqual(normalize("2468135000969"), "02468135000969")
        self.assertEqual(normalize("2468135000969 "), "02468135000969")
        self.assertEqual(normalize("02468135000969"), "02468135000969")
        self.assertEqual(normalize("52998224725"), "52998224725")
        self.assertEqual(normalize("0"), "")
        self.assertEqual(normalize("123"), "")
        event.partner_document = "2468135000969"
        self.assertEqual(
            event._get_transit_line_label(),
            f"P00248 {self.partner_a.name} 02.468.135/0009-69 02.468.135/0001-01",
        )
        # invalid document: fall back to the partner registered one
        event.partner_document = "0"
        self.assertIn("02.468.135/0001-01", event._get_transit_line_label())

# Copyright (C) 2021  Ygor Carvalho - KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from freezegun import freeze_time

from odoo import Command, fields
from odoo.tests.common import tagged

from .common import AccountMoveBRCommon


@tagged("post_install", "-at_install")
class TestInvoiceRefund(AccountMoveBRCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.configure_normal_company_taxes()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))

        cls.sale_account = cls.env["account.account"].create(
            dict(
                code="X1020",
                name="Product Refund Sales - (test)",
                account_type="income",
            )
        )

        cls.refund_journal = cls.env["account.journal"].create(
            dict(
                name="Refund Journal - (test)",
                code="TREJ",
                type="sale",
                refund_sequence=True,
                default_account_id=cls.sale_account.id,
            )
        )

        cls.reverse_vals = {
            "date": fields.Date.from_string("2019-02-01"),
            "reason": "no reason",
            # "refund_method": "refund",
            "journal_id": cls.refund_journal.id,
        }

        cls.invoice = cls._create_test_invoice("Test Refund Invoice", "Refund Test")

    @classmethod
    def _create_test_invoice(cls, name, line_name):
        """Helper method to create a test invoice with standard configuration"""
        return cls.env["account.move"].create(
            dict(
                name=name,
                move_type="out_invoice",
                invoice_payment_term_id=cls.env.ref(
                    "account.account_payment_term_advance"
                ).id,
                partner_id=cls.env.ref("l10n_br_base.res_partner_cliente1_sp").id,
                journal_id=cls.refund_journal.id,
                document_type_id=cls.env.ref("l10n_br_fiscal.document_55").id,
                document_serie_id=cls.empresa_lc_document_55_serie_1.id,
                invoice_line_ids=[
                    (
                        0,
                        0,
                        {
                            "product_id": cls.env.ref("product.product_product_6").id,
                            "quantity": 1.0,
                            "price_unit": 100.0,
                            "account_id": cls.env["account.account"]
                            .search(
                                [
                                    (
                                        "account_type",
                                        "=",
                                        "income",
                                    ),
                                    ("company_ids", "in", cls.env.company.id),
                                ],
                                limit=1,
                            )
                            .id,
                            "name": line_name,
                            "uom_id": cls.env.ref("uom.product_uom_unit").id,
                        },
                    )
                ],
            )
        )

    def _create_fiscal_operation(self, name, code, has_journal=False):
        """Helper method to create a fiscal operation for testing"""
        vals = {
            "name": name,
            "code": code,
            "fiscal_operation_type": "out",
            "fiscal_type": "sale",
        }
        if has_journal:
            vals["journal_id"] = self.refund_journal.id
        return self.env["l10n_br_fiscal.operation"].create(vals)

    def _create_move_reversal(
        self, invoice, force_fiscal_operation_id=None, journal_id=None
    ):
        """Helper method to create AccountMoveReversal with proper context"""
        invoice.action_post()
        vals = {}
        if journal_id:
            vals["journal_id"] = journal_id
        if force_fiscal_operation_id:
            vals["force_fiscal_operation_id"] = force_fiscal_operation_id.id

        return (
            self.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create(vals)
        )

    def test_refund(self):
        """Test refund creation with proper fiscal operations.

        In Odoo 17, we cannot modify posted invoice lines, so we create
        the invoice with fiscal operations already set.
        """
        reverse_vals = self.reverse_vals

        # Create invoice with fiscal operations already set (Odoo 17 constraint)
        invoice = self.env["account.move"].create(
            dict(
                name="Test Refund Invoice With Op",
                move_type="out_invoice",
                invoice_payment_term_id=self.env.ref(
                    "account.account_payment_term_advance"
                ).id,
                partner_id=self.env.ref("l10n_br_base.res_partner_cliente1_sp").id,
                journal_id=self.refund_journal.id,
                document_type_id=self.env.ref("l10n_br_fiscal.document_55").id,
                document_serie_id=self.empresa_lc_document_55_serie_1.id,
                fiscal_operation_id=self.env.ref("l10n_br_fiscal.fo_venda").id,
                invoice_line_ids=[
                    (
                        0,
                        0,
                        {
                            "product_id": self.env.ref("product.product_product_6").id,
                            "quantity": 1.0,
                            "price_unit": 100.0,
                            "account_id": self.env["account.account"]
                            .search(
                                [
                                    ("account_type", "=", "income"),
                                    ("company_ids", "in", self.env.company.id),
                                ],
                                limit=1,
                            )
                            .id,
                            "name": "Refund Test With Op",
                            "uom_id": self.env.ref("uom.product_uom_unit").id,
                            "fiscal_operation_id": self.env.ref(
                                "l10n_br_fiscal.fo_venda"
                            ).id,
                            "fiscal_operation_line_id": self.env.ref(
                                "l10n_br_fiscal.fo_venda_venda"
                            ).id,
                        },
                    )
                ],
            )
        )

        self.assertEqual(
            invoice.state,
            "draft",
            "Invoice should be in state Draft",
        )

        invoice.action_post()
        self.assertEqual(
            invoice.state,
            "posted",
            "Invoice should be in state Posted",
        )

        move_reversal = (
            self.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create(reverse_vals)
        )

        reversal = move_reversal.reverse_moves()
        reverse_move = self.env["account.move"].browse(reversal["res_id"])

        self.assertTrue(reverse_move)

        self.assertEqual(
            reverse_move.operation_name,
            "Devolução de Venda",
            "The refund process was unsuccessful.",
        )

    def test_refund_references_the_returned_document(self):
        """The return of a NF-e references it (finNFe 4)."""
        key = "35190114572457000185550010000000011000000010"
        operation = self.env.ref("l10n_br_fiscal.fo_venda")
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.env.ref("l10n_br_base.res_partner_cliente1_sp").id,
                "journal_id": self.refund_journal.id,
                "document_type_id": self.env.ref("l10n_br_fiscal.document_55").id,
                "document_serie_id": self.empresa_lc_document_55_serie_1.id,
                "fiscal_operation_id": operation.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": self.env.ref("product.product_product_6").id,
                            "quantity": 1.0,
                            "price_unit": 100.0,
                            "fiscal_operation_id": operation.id,
                            "fiscal_operation_line_id": self.env.ref(
                                "l10n_br_fiscal.fo_venda_venda"
                            ).id,
                        }
                    )
                ],
            }
        )
        invoice.fiscal_document_id.document_key = key
        reversal = self._create_move_reversal(
            invoice, journal_id=self.refund_journal.id
        ).reverse_moves()
        refund = self.env["account.move"].browse(reversal["res_id"])

        related = refund.fiscal_document_id.document_related_ids
        self.assertEqual(related.document_key, key)
        self.assertEqual(related.document_related_id, invoice.fiscal_document_id)

    def test_refund_force_fiscal_operation(self):
        reverse_vals = self.reverse_vals
        invoice = self.invoice

        invoice.with_context(
            check_move_validity=False
        ).fiscal_operation_id = self.env.ref("l10n_br_fiscal.fo_venda")
        invoice.with_context(
            check_move_validity=False, force_delete=True
        ).invoice_line_ids.write(
            {
                "fiscal_operation_id": self.env.ref("l10n_br_fiscal.fo_venda").id,
                "fiscal_operation_line_id": self.env.ref(
                    "l10n_br_fiscal.fo_venda_venda"
                ).id,
            }
        )

        invoice.action_post()
        self.assertEqual(
            invoice.state,
            "posted",
            "Invoice should be in state Posted",
        )

        reverse_vals.update(
            {
                "force_fiscal_operation_id": self.env.ref(
                    "l10n_br_fiscal.fo_simples_remessa"
                ).id
            }
        )
        move_reversal = (
            self.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create(reverse_vals)
        )

        reversal = move_reversal.reverse_moves()
        reverse_move = self.env["account.move"].browse(reversal["res_id"])

        self.assertTrue(reverse_move)

        self.assertEqual(
            reverse_move.operation_name,
            "Simples Remessa",
            "The force fiscal operation process was unsuccessful.",
        )

    def test_compute_journal_id_with_force_fiscal_operation_journal(self):
        """Test _compute_journal_id when force_fiscal_operation has journal_id"""
        fiscal_operation = self._create_fiscal_operation(
            "Test Operation with Journal", "TEST_OP", has_journal=True
        )

        # Create a different journal to test the override
        different_journal = self.env["account.journal"].create(
            {
                "name": "Different Journal - (test)",
                "code": "DIFF",
                "type": "sale",
                "default_account_id": self.sale_account.id,
            }
        )

        invoice = self._create_test_invoice("Test Refund Invoice 2", "Refund Test 2")
        move_reversal = self._create_move_reversal(
            invoice,
            force_fiscal_operation_id=fiscal_operation,
            journal_id=different_journal.id,
        )

        # Store original journal_id
        original_journal_id = move_reversal.journal_id.id

        move_reversal._compute_journal_id()

        # Should be overridden by force_fiscal_operation_id.journal_id
        self.assertEqual(
            move_reversal.journal_id.id,
            self.refund_journal.id,
            "Journal ID should be set from force_fiscal_operation_id.journal_id",
        )
        self.assertNotEqual(
            move_reversal.journal_id.id,
            original_journal_id,
            "Journal ID should be overridden by force_fiscal_operation_id.journal_id",
        )

    def test_compute_journal_id_without_force_fiscal_operation_journal(self):
        """Test _compute_journal_id when force_fiscal_operation has no journal_id"""
        fiscal_operation = self._create_fiscal_operation(
            "Test Operation without Journal", "TEST_OP_NO_JOURNAL", has_journal=False
        )

        invoice = self._create_test_invoice("Test Refund Invoice 3", "Refund Test 3")
        move_reversal = self._create_move_reversal(
            invoice,
            force_fiscal_operation_id=fiscal_operation,
            journal_id=self.refund_journal.id,
        )

        # Store original journal_id
        original_journal_id = move_reversal.journal_id.id

        move_reversal._compute_journal_id()

        # Should remain unchanged since force_fiscal_operation has no journal_id
        self.assertEqual(
            move_reversal.journal_id.id,
            original_journal_id,
            "Journal ID should remain unchanged when force_fiscal_operation\
                has no journal_id",
        )

    def test_compute_journal_id_without_force_fiscal_operation_id(self):
        """Test _compute_journal_id when force_fiscal_operation_id is not set"""
        invoice = self._create_test_invoice("Test Refund Invoice 4", "Refund Test 4")
        move_reversal = self._create_move_reversal(
            invoice, journal_id=self.refund_journal.id
        )

        # Store original journal_id
        original_journal_id = move_reversal.journal_id.id

        move_reversal._compute_journal_id()

        # Should remain unchanged since there's no force_fiscal_operation_id
        self.assertEqual(
            move_reversal.journal_id.id,
            original_journal_id,
            "Journal ID should remain unchanged when force_fiscal_operation_id\
                 is not set",
        )

    def test_reversal_create_without_journal_id_uses_force_operation_journal(self):
        fiscal_operation = self.env.ref("l10n_br_fiscal.fo_devolucao_venda")
        fiscal_operation.with_company(self.env.company).journal_id = self.refund_journal

        invoice = self._create_test_invoice(
            "Test Refund Invoice without journal_id",
            "Refund Test without journal_id",
        )
        move_reversal = self._create_move_reversal(
            invoice,
            force_fiscal_operation_id=fiscal_operation,
            journal_id=None,
        )

        self.assertEqual(move_reversal.journal_id.id, self.refund_journal.id)

    def test_refund_as_credit_note(self):
        """A refund on a credit note operation is a credit note, whose type
        is set on the refund (NT 2025.002)."""
        credit_note = self.env["l10n_br_fiscal.operation"].create(
            {
                "name": "Nota de Crédito",
                "code": "NC",
                "fiscal_operation_type": "in",
                "fiscal_type": "sale_refund",
                "edoc_purpose": "5",
            }
        )
        invoice = self._create_test_invoice("Test Credit Note", "Credit Note Test")
        # the reversal needs the fiscal operation of the source invoice
        invoice.with_context(
            check_move_validity=False
        ).fiscal_operation_id = self.env.ref("l10n_br_fiscal.fo_venda")
        invoice.with_context(
            check_move_validity=False, force_delete=True
        ).invoice_line_ids.write(
            {
                "fiscal_operation_id": self.env.ref("l10n_br_fiscal.fo_venda").id,
                "fiscal_operation_line_id": self.env.ref(
                    "l10n_br_fiscal.fo_venda_venda"
                ).id,
            }
        )
        move_reversal = self._create_move_reversal(
            invoice,
            force_fiscal_operation_id=credit_note,
            journal_id=self.refund_journal.id,
        )
        reversal = move_reversal.reverse_moves()
        refund = self.env["account.move"].browse(reversal["res_id"])

        self.assertEqual(refund.edoc_purpose, "5")
        self.assertFalse(refund.edoc_refund_credit_type)
        refund.edoc_refund_credit_type = "04"
        self.assertEqual(refund.fiscal_document_id.edoc_refund_credit_type, "04")

    def _create_ibscbs_invoice(self, document_date):
        operation = self.env.ref("l10n_br_fiscal.fo_venda")
        (operation | operation.return_fiscal_operation_id).line_ids.write(
            {
                "tax_classification_id": self.env.ref(
                    "l10n_br_fiscal.tax_classification_000001"
                ).id
            }
        )
        return self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.env.ref("l10n_br_base.res_partner_cliente1_sp").id,
                "journal_id": self.refund_journal.id,
                "document_type_id": self.env.ref("l10n_br_fiscal.document_55").id,
                "document_serie_id": self.empresa_lc_document_55_serie_1.id,
                "document_date": document_date,
                "fiscal_operation_id": operation.id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product_a.id,
                            "price_unit": 100.0,
                            "fiscal_operation_id": operation.id,
                            "fiscal_operation_line_id": self.env.ref(
                                "l10n_br_fiscal.fo_venda_revenda"
                            ).id,
                        },
                    )
                ],
            }
        )

    def _reverse_ibscbs_invoice(self, invoice):
        reversal = (
            self.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"journal_id": invoice.journal_id.id})
            .reverse_moves()
        )
        return self.env["account.move"].browse(reversal["res_id"])

    def test_refund_keeps_tax_of_the_invoice_date(self):
        """The return of an invoice older than the replacement of a tax."""
        old_tax = self.env.ref("l10n_br_fiscal.tax_cbs_0_9")
        old_tax.replaced_on = "2020-01-01"
        invoice = self._create_ibscbs_invoice("2019-12-15")
        self.assertEqual(invoice.invoice_line_ids.cbs_tax_id, old_tax)
        invoice.action_post()
        refund = self._reverse_ibscbs_invoice(invoice)
        self.assertEqual(refund.invoice_line_ids.cbs_tax_id, old_tax)

    def _assert_ibscbs_amounts(self, move, on_top):
        """Totals, receivable and entry of an invoice of 100.00."""
        line = move.invoice_line_ids
        rtc_amount = line.ibs_value + line.cbs_value
        self.assertAlmostEqual(line.cbs_value, 10.4 * line.cbs_base / 100, 2)
        self.assertGreater(rtc_amount, 0.0)
        self.assertAlmostEqual(line.amount_rtc_not_included, on_top and rtc_amount)
        others = line.amount_tax_not_included - line.amount_rtc_not_included
        total = 100.0 + others + (on_top and rtc_amount)
        self.assertAlmostEqual(move.fiscal_amount_total, total)
        self.assertAlmostEqual(move.amount_total, total)
        self.assertAlmostEqual(move.tax_totals["total_amount_currency"], total)
        receivable = move.line_ids.filtered(
            lambda aml: aml.account_id.account_type == "asset_receivable"
        )
        self.assertAlmostEqual(abs(sum(receivable.mapped("balance"))), total)
        self.assertAlmostEqual(sum(move.line_ids.mapped("balance")), 0.0)
        self.assertAlmostEqual(line.price_total, total)
        cbs_lines = move.line_ids.filtered(
            lambda aml: aml.tax_line_id.tax_group_id.fiscal_tax_group_id.tax_domain
            == "cbs"
        )
        self.assertAlmostEqual(
            max(cbs_lines.mapped(lambda aml: abs(aml.balance)), default=0.0),
            line.cbs_value,
        )
        return line.balance

    def test_ibs_and_cbs_on_top_of_price_by_date(self):
        """In the price until 2027-02-28 and on top of it from 2027-03-01 on, in
        the invoice, in its entry and in the refund, that follows the invoice."""
        february = self._create_ibscbs_invoice("2027-02-15 12:00:00")
        february_revenue = self._assert_ibscbs_amounts(february, on_top=False)
        march = self._create_ibscbs_invoice("2027-03-15 12:00:00")
        self._assert_ibscbs_amounts(march, on_top=True)

        # a draft moved to the other side of the date
        february._remap_fiscal_lines(
            document_date=fields.Datetime.to_datetime("2027-03-15 12:00:00")
        )
        self._assert_ibscbs_amounts(february, on_top=True)
        february._remap_fiscal_lines(
            document_date=fields.Datetime.to_datetime("2027-02-15 12:00:00")
        )
        self.assertAlmostEqual(
            self._assert_ibscbs_amounts(february, on_top=False), february_revenue
        )

        for invoice, on_top in ((february, False), (march, True)):
            invoice.action_post()
            self._assert_ibscbs_amounts(invoice, on_top)
            self._assert_ibscbs_amounts(self._reverse_ibscbs_invoice(invoice), on_top)

    def test_draft_confirmed_on_another_date(self):
        """A draft without date of 2026, confirmed later, has the IBS and the CBS
        of the confirmation and keeps the other values, that may be typed."""
        with freeze_time("2026-12-30 12:00:00"):
            invoice = self._create_ibscbs_invoice(False)
            line = invoice.invoice_line_ids
            self.assertEqual(
                line.cbs_tax_id, self.env.ref("l10n_br_fiscal.tax_cbs_0_9")
            )
            line.fiscal_document_line_id.write(
                {"icmsfcp_base": 100.0, "icmsfcp_value": 3.0}
            )
            icms = line.icms_value
        for date, on_top in (
            ("2027-01-05 12:00:00", False),
            ("2027-03-05 12:00:00", True),
        ):
            with freeze_time(date):
                invoice._update_rtc_taxes()
                self._assert_ibscbs_amounts(invoice, on_top)
            self.assertEqual(
                line.cbs_tax_id, self.env.ref("l10n_br_fiscal.tax_cbs_10_4")
            )
            self.assertEqual(line.icmsfcp_value, 3.0)
            self.assertEqual(line.icms_value, icms)
        with freeze_time("2027-03-05 12:00:00"):
            invoice.action_post()
        self._assert_ibscbs_amounts(invoice, on_top=True)

    def test_values_copied_from_another_date(self):
        """The line created with the tax of another date, as from an order or from
        a transfer, has the one of its document."""
        for tax, date, expected in (
            ("tax_cbs_0_9", "2027-03-15 12:00:00", "tax_cbs_10_4"),
            ("tax_cbs_10_4", "2026-12-15 12:00:00", "tax_cbs_0_9"),
        ):
            invoice = self._create_ibscbs_invoice(date)
            line = invoice.invoice_line_ids
            values = {
                "product_id": line.product_id.id,
                "price_unit": 100.0,
                "fiscal_operation_id": line.fiscal_operation_id.id,
                "fiscal_operation_line_id": line.fiscal_operation_line_id.id,
                "cbs_tax_id": self.env.ref(f"l10n_br_fiscal.{tax}").id,
            }
            invoice.write(
                {"invoice_line_ids": [Command.clear(), Command.create(values)]}
            )
            line = invoice.invoice_line_ids
            self.assertEqual(
                line.cbs_tax_id, self.env.ref(f"l10n_br_fiscal.{expected}")
            )
            self.assertAlmostEqual(
                line.cbs_value, line.cbs_tax_id.percent_amount * line.cbs_base / 100, 2
            )

    def test_draft_with_only_ibs_and_cbs(self):
        """The account taxes are the same with any rate of the CBS: the tax lines
        of the entry have to follow the fiscal line."""
        with freeze_time("2026-12-30 12:00:00"):
            invoice = self._create_ibscbs_invoice(False)
            fiscal_line = invoice.invoice_line_ids.fiscal_document_line_id
            invoice.invoice_line_ids.write(
                {
                    field: False
                    for field in ("icms_tax_id", "ipi_tax_id", "pis_tax_id")
                    + ("cofins_tax_id", "icmsfcp_tax_id")
                }
            )
        self.assertEqual(
            set(fiscal_line.fiscal_tax_ids.mapped("tax_domain")), {"ibs", "cbs"}
        )
        self.env.flush_all()
        self.env.invalidate_all()
        with freeze_time("2027-01-05 12:00:00"):
            invoice.action_post()
        self._assert_ibscbs_amounts(invoice, on_top=False)

        # 0.9% of 0.50 is zero, and 10.4% is not; with the value written by hand
        for price, cbs_value in ((0.5, None), (100.0, 0.91)):
            with freeze_time("2026-12-30 12:00:00"):
                invoice = self._create_ibscbs_invoice(False)
                invoice.invoice_line_ids.write(
                    {
                        field: False
                        for field in ("icms_tax_id", "ipi_tax_id", "pis_tax_id")
                        + ("cofins_tax_id", "icmsfcp_tax_id")
                    }
                )
                invoice.invoice_line_ids.price_unit = price
                if cbs_value:
                    fiscal_line = invoice.invoice_line_ids.fiscal_document_line_id
                    fiscal_line.cbs_value = cbs_value
            with freeze_time("2027-01-05 12:00:00"):
                invoice.action_post()
            line = invoice.invoice_line_ids
            self.assertAlmostEqual(line.cbs_value, price * 0.104, 2)
            self.assertAlmostEqual(sum(invoice.line_ids.mapped("balance")), 0.0)
            self.assertAlmostEqual(invoice.amount_total, price)

    def test_rate_of_the_document_of_the_partner(self):
        """The supplier may charge 0.9% until February: only the taxes in the price
        or on top of it follow the date."""
        old_tax = self.env.ref("l10n_br_fiscal.tax_cbs_0_9")
        operation = self.env.ref("l10n_br_fiscal.fo_compras")
        operation.return_fiscal_operation_id.line_ids.tax_classification_id = (
            self.env.ref("l10n_br_fiscal.tax_classification_000001")
        )
        operation_line = self.env.ref("l10n_br_fiscal.fo_compras_compras")
        with freeze_time("2027-01-05 12:00:00"):
            bill = self.env["account.move"].create(
                {
                    "move_type": "in_invoice",
                    "partner_id": self.env.ref("l10n_br_base.res_partner_akretion").id,
                    "document_type_id": self.env.ref("l10n_br_fiscal.document_55").id,
                    "document_serie": "1",
                    "document_number": "77",
                    "invoice_date": "2027-01-04",
                    "issuer": "partner",
                    "fiscal_operation_id": operation.id,
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "product_id": self.product_a.id,
                                "price_unit": 100.0,
                                "fiscal_operation_id": operation.id,
                                "fiscal_operation_line_id": operation_line.id,
                                "cbs_tax_id": old_tax.id,
                            }
                        )
                    ],
                }
            )
            self.assertEqual(bill.invoice_line_ids.cbs_tax_id, old_tax)
            bill._update_rtc_taxes()
            self.assertEqual(bill.invoice_line_ids.cbs_tax_id, old_tax)
            # the return has the rate of the bill, not the one of its date
            bill.action_post()
            refund = self._reverse_ibscbs_invoice(bill)
            for _step in range(2):
                self.assertEqual(refund.invoice_line_ids.cbs_tax_id, old_tax)
                self.assertEqual(
                    refund.invoice_line_ids.cbs_value, bill.invoice_line_ids.cbs_value
                )
                if refund.state == "draft":
                    refund.action_post()

    def test_draft_confirmed_by_the_fiscal_document(self):
        """The entry has the CBS of the document, and the receivable the price."""
        with freeze_time("2026-12-30 12:00:00"):
            invoice = self._create_ibscbs_invoice(False)
        self.env.flush_all()
        self.env.invalidate_all()
        with freeze_time("2027-01-05 12:00:00"):
            invoice.fiscal_document_id.action_document_confirm()
        self.assertEqual(invoice.state, "posted")
        self.assertEqual(
            invoice.invoice_line_ids.cbs_tax_id,
            self.env.ref("l10n_br_fiscal.tax_cbs_10_4"),
        )
        self._assert_ibscbs_amounts(invoice, on_top=False)

    def test_vendor_bill_day_in_any_timezone(self):
        """The midnight of 2027-03-01 in UTC is still February in Brazil."""
        for tz in ("UTC", "Europe/Lisbon", "America/Sao_Paulo"):
            self.env.user.tz = tz
            for day, on_top in (("2027-02-28", False), ("2027-03-01", True)):
                bill = self.env["account.move"].new(
                    {"issuer": "partner", "invoice_date": day}
                )
                group = self.env.ref("l10n_br_fiscal.tax_group_cbs")
                self.assertEqual(
                    not group._is_tax_included(bill._get_fiscal_reference_date()),
                    on_top,
                    (tz, day),
                )

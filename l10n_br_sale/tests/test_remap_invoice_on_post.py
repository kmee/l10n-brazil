# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from datetime import datetime
from unittest import mock

from odoo import fields
from odoo.tests import Form, TransactionCase, tagged

T_ORDER = datetime(2026, 12, 30, 15, 0, 0)  # 12:00 BRT
T_2027 = datetime(2027, 1, 1, 15, 0, 0)


@tagged("post_install", "-at_install")
class TestRemapInvoiceOfDecemberOrder(TransactionCase):
    """The invoice of an order of December created and posted in January gets
    the rules of January, not the ones copied from the order line."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.env.user.company_ids |= cls.company
        cls.env.user.company_id = cls.company
        cls.env.user.tz = "America/Sao_Paulo"
        cls.env.user.groups_id += cls.env.ref("l10n_br_fiscal.group_user")
        cls.partner = cls.env.ref("l10n_br_base.res_partner_cliente1_sp")
        cls.operation = cls.env.ref("l10n_br_fiscal.fo_venda")
        cls.product = cls.env.ref("product.product_product_27")
        ibs_group = cls.env.ref("l10n_br_fiscal.tax_group_ibs")
        cls.tax_2026 = cls.env.ref("l10n_br_fiscal.tax_ibs_0_1")
        cls.tax_2027 = cls.env["l10n_br_fiscal.tax"].create(
            {
                "name": "IBS 0,05% UF + 0,05% Mun (test)",
                "tax_group_id": ibs_group.id,
                "percent_amount": 0.10,
                "percent_reduction": 0.0,
                "percent_debit_credit": 0.0,
                "value_amount": 0.0,
                "icmsst_mva_percent": 0.0,
                "icmsst_value": 0.0,
                "ibs_mun_percent": 0.05,
                "cst_in_id": cls.env.ref("l10n_br_fiscal.cst_ibs_000").id,
                "cst_out_id": cls.env.ref("l10n_br_fiscal.cst_ibs_000").id,
            }
        )
        for operation_line in cls.operation.line_ids:
            for tax, dates in (
                (cls.tax_2026, {"date_end": "2026-12-31 23:59:59"}),
                (cls.tax_2027, {"date_start": "2027-01-01 00:00:00"}),
            ):
                cls.env["l10n_br_fiscal.tax.definition"].create(
                    {
                        "code": f"IBS{tax.id}"[:8],
                        "name": tax.name,
                        "tax_group_id": ibs_group.id,
                        "tax_id": tax.id,
                        "fiscal_operation_line_id": operation_line.id,
                        "state": "approved",
                        **dates,
                    }
                )

    def _order_of_december(self):
        with (
            mock.patch.object(fields.Datetime, "now", staticmethod(lambda *a: T_ORDER)),
            mock.patch.object(
                fields.Date, "today", staticmethod(lambda *a: T_ORDER.date())
            ),
        ):
            form = Form(self.env["sale.order"])
            form.partner_id = self.partner
            form.fiscal_operation_id = self.operation
            with form.order_line.new() as line_form:
                line_form.product_id = self.product
                line_form.product_uom_qty = 1.0
                line_form.price_unit = 200000.0
            order = form.save()
            order.action_confirm()
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE sale_order_line SET create_date = %s WHERE order_id = %s",
            (T_ORDER, order.id),
        )
        self.env.invalidate_all()
        return order

    def _set_creation_date(self, move, when):
        self.env.flush_all()
        for table, ids in (
            ("account_move", move.ids),
            ("account_move_line", move.line_ids.ids),
            ("l10n_br_fiscal_document", move.fiscal_document_id.ids),
            (
                "l10n_br_fiscal_document_line",
                move.invoice_line_ids.fiscal_document_line_id.ids,
            ),
        ):
            self.env.cr.execute(
                f"UPDATE {table} SET create_date = %s WHERE id IN %s",  # noqa: S608
                (when, tuple(ids) or (0,)),
            )
        self.env.invalidate_all()

    def test_invoice_of_an_order_of_december_posted_in_2027(self):
        order = self._order_of_december()
        order_line = order.order_line
        self.assertEqual(order_line.ibs_tax_id, self.tax_2026)
        with (
            mock.patch.object(fields.Datetime, "now", staticmethod(lambda *a: T_2027)),
            mock.patch.object(
                fields.Date, "today", staticmethod(lambda *a: T_2027.date())
            ),
        ):
            invoice = order._create_invoices(final=True)
            fiscal_line = invoice.invoice_line_ids.fiscal_document_line_id
            # create_date comes from the transaction, not from the mocked clock
            self._set_creation_date(invoice, T_2027)
            self.assertEqual(fiscal_line.ibs_tax_id, self.tax_2026)
            self.assertEqual(invoice._fiscal_mapping_date(), T_ORDER)
            invoice._remap_fiscal_lines_on_post()
        self.assertEqual(fiscal_line.ibs_tax_id, self.tax_2027)
        self.assertEqual(fiscal_line.ibs_mun_percent, 0.05)
        self.assertTrue(fiscal_line.ibs_mun_value)

# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from freezegun import freeze_time

from odoo.tests import tagged

from odoo.addons.sale.tests.common import SaleCommon


@tagged("post_install", "-at_install")
class TestSaleRtcByDate(SaleCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.env.user.company_ids |= cls.company
        cls.env.user.company_id = cls.company
        cls.env = cls.env(
            context=dict(cls.env.context, allowed_company_ids=cls.company.ids)
        )
        cls.customer = cls.env.ref("l10n_br_base.res_partner_cliente1_sp")
        cls.operation = cls.env.ref("l10n_br_fiscal.fo_venda")
        cls.operation_line = cls.env.ref("l10n_br_fiscal.fo_venda_revenda")
        cls.operation_line.tax_classification_id = cls.env.ref(
            "l10n_br_fiscal.tax_classification_000001"
        )
        cls.product_order = cls.env.ref("product.product_product_7")
        cls.product_order.invoice_policy = "order"

    def _create_order(self, date, quantity=2):
        with freeze_time(date):
            order = self.env["sale.order"].create(
                {
                    "partner_id": self.env.ref(
                        "l10n_br_base.res_partner_cliente1_sp"
                    ).id,
                    "company_id": self.company.id,
                    "fiscal_operation_id": self.operation.id,
                    "order_line": [
                        (
                            0,
                            0,
                            {
                                "product_id": self.product_order.id,
                                "product_uom_qty": quantity,
                                "price_unit": 500.0,
                                "fiscal_operation_id": self.operation.id,
                                "fiscal_operation_line_id": self.operation_line.id,
                            },
                        )
                    ],
                }
            )
            order.action_confirm()
        return order

    def test_invoice_has_the_taxes_of_its_date(self):
        """Not the ones of the order: the rate of the CBS and the price of the
        taxes change between both."""
        old_tax = self.env.ref("l10n_br_fiscal.tax_cbs_0_9")
        new_tax = self.env.ref("l10n_br_fiscal.tax_cbs_10_4")
        for order_date, invoice_date, tax, on_top in (
            ("2026-12-20 12:00:00", "2026-12-30 12:00:00", old_tax, False),
            ("2026-12-20 12:00:00", "2027-01-05 12:00:00", new_tax, False),
            ("2027-02-20 12:00:00", "2027-03-05 12:00:00", new_tax, True),
        ):
            order = self._create_order(order_date)
            line = order.order_line
            order_total = order.amount_total
            with freeze_time(invoice_date):
                invoice = order._create_invoices()
            invoiced = invoice.invoice_line_ids
            self.assertEqual(invoiced.cbs_tax_id, tax)
            self.assertAlmostEqual(
                invoiced.cbs_value, tax.percent_amount * invoiced.cbs_base / 100, 2
            )
            self.assertEqual(invoiced.icms_value, line.icms_value)
            rtc_amount = on_top and invoiced.ibs_value + invoiced.cbs_value
            self.assertAlmostEqual(invoiced.amount_rtc_not_included, rtc_amount, 2)
            self.assertAlmostEqual(invoice.amount_total, order_total + rtc_amount, 2)

    def test_partial_invoice(self):
        order = self._create_order("2027-02-20 12:00:00")
        self.product_order.invoice_policy = "delivery"
        order.order_line.qty_delivered = 1
        with freeze_time("2027-03-05 12:00:00"):
            invoice = order._create_invoices()
        line = invoice.invoice_line_ids
        self.assertEqual(line.quantity, 1)
        self.assertAlmostEqual(
            line.amount_rtc_not_included, line.ibs_value + line.cbs_value, 2
        )

    def test_print_of_lines_of_both_sides_of_the_date(self):
        order = self._create_order("2027-02-20 12:00:00")
        with freeze_time("2027-03-05 12:00:00"):
            line = order.order_line.copy({"order_id": order.id})
            line.product_uom_qty = 3
            self.company.report_fiscal_totals = True
            on_top = sum(order.order_line.mapped("amount_rtc_not_included"))
            self.assertGreater(on_top, 0.0)
            totals = order._get_report_fiscal_totals()
        self.assertTrue(totals)
        total = next(amount for _label, amount, strong in totals["rows"] if strong)
        self.assertAlmostEqual(total, order.fiscal_amount_total, 2)

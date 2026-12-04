# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).

from odoo.tests import Form, TransactionCase
from odoo.tests.common import tagged


@tagged("post_install", "-at_install")
class TestSaleOrderLineFiscalOperation(TransactionCase):
    """A line without fiscal operation gets the one of the order, even when it
    is not created through the form view (quotation template, product pack,
    copy of the order, server side create)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(
            context=dict(
                cls.env.context, tracking_disable=True, test_queue_job_no_delay=True
            )
        )
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.env.user.company_ids |= cls.company
        cls.env.user.company_id = cls.company
        cls.partner = cls.env.ref("l10n_br_base.res_partner_cliente1_sp")
        cls.product = cls.env.ref("product.product_product_27")
        cls.fiscal_operation = cls.env.ref("l10n_br_fiscal.fo_venda")
        cls.operation_line = cls.fiscal_operation.line_definition(
            cls.company, cls.partner, cls.product
        )

    def _create_order(self, lines=True, **kwargs):
        vals = {
            "company_id": self.company.id,
            "partner_id": self.partner.id,
            "fiscal_operation_id": self.fiscal_operation.id,
        }
        if lines:
            vals["order_line"] = [
                (
                    0,
                    0,
                    {
                        "product_id": self.product.id,
                        "product_uom_qty": 2.0,
                        "price_unit": 100.0,
                    },
                )
            ]
        vals.update(kwargs)
        return self.env["sale.order"].create(vals)

    def _assert_line_has_operation(self, line):
        self.assertEqual(line.fiscal_operation_id, self.fiscal_operation)
        self.assertEqual(line.fiscal_operation_line_id, self.operation_line)
        self.assertTrue(line.fiscal_tax_ids)
        self.assertTrue(line.fiscal_amount_tax)
        self.assertEqual(line.price_tax, line.fiscal_amount_tax)

    def _assert_invoice_is_fiscal(self, order):
        order.action_confirm()
        invoice = order._create_invoices(final=True)
        self.assertEqual(len(invoice), 1)
        self.assertEqual(invoice.fiscal_operation_id, self.fiscal_operation)
        inv_lines = invoice.invoice_line_ids.filtered(
            lambda ln: ln.display_type == "product"
        )
        self.assertEqual(len(inv_lines), len(order.order_line))
        for inv_line in inv_lines:
            self.assertEqual(inv_line.fiscal_operation_id, self.fiscal_operation)
            self.assertTrue(inv_line.fiscal_operation_line_id)
            self.assertTrue(inv_line.price_subtotal)
        self.assertTrue(invoice.amount_total)
        self.assertAlmostEqual(invoice.amount_total, order.amount_total, places=2)

    def test_line_created_without_onchange(self):
        order = self._create_order()
        self._assert_line_has_operation(order.order_line)
        self._assert_invoice_is_fiscal(order)

    def test_line_added_to_existing_order(self):
        order = self._create_order(lines=False)
        line = self.env["sale.order.line"].create(
            {
                "order_id": order.id,
                "product_id": self.product.id,
                "product_uom_qty": 1.0,
                "price_unit": 50.0,
            }
        )
        self._assert_line_has_operation(line)

    def _other_operation(self):
        other = self.env["l10n_br_fiscal.operation"].search(
            [
                ("fiscal_operation_type", "=", "out"),
                ("state", "=", "approved"),
                ("id", "!=", self.fiscal_operation.id),
            ],
            limit=1,
        )
        self.assertTrue(other)
        return other

    def test_line_operation_set_explicitly_is_kept(self):
        other = self._other_operation()
        order = self._create_order(lines=False)
        line = self.env["sale.order.line"].create(
            {
                "order_id": order.id,
                "product_id": self.product.id,
                "price_unit": 50.0,
                "fiscal_operation_id": other.id,
            }
        )
        self.assertEqual(line.fiscal_operation_id, other)

    def test_copy_of_order(self):
        order = self._create_order()
        new_order = order.copy()
        self.assertEqual(new_order.fiscal_operation_id, self.fiscal_operation)
        self._assert_line_has_operation(new_order.order_line)
        self._assert_invoice_is_fiscal(new_order)

    def test_copy_of_order_without_operation_on_the_lines(self):
        """Lines left without operation (older data) get it when copied."""
        order = self._create_order()
        order.order_line.write({"fiscal_operation_id": False})
        new_order = order.copy()
        self._assert_line_has_operation(new_order.order_line)

    def test_quotation_template(self):
        template = self.env["sale.order.template"].create(
            {
                "name": "Template fiscal",
                "sale_order_template_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "name": self.product.name,
                            "product_uom_qty": 3.0,
                        },
                    )
                ],
            }
        )
        # The template lines come from the onchange of the template, as in the
        # form view, and are then saved by the create of the lines.
        order_form = Form(self.env["sale.order"])
        order_form.company_id = self.company
        order_form.partner_id = self.partner
        order_form.fiscal_operation_id = self.fiscal_operation
        order_form.sale_order_template_id = template
        order = order_form.save()
        lines = order.order_line.filtered(lambda ln: not ln.display_type)
        self.assertEqual(len(lines), 1)
        self._assert_line_has_operation(lines)
        self._assert_invoice_is_fiscal(order)

    def test_order_gets_its_operation_after_the_lines(self):
        order = self._create_order(fiscal_operation_id=False)
        self.assertFalse(order.order_line.fiscal_operation_id)
        order.fiscal_operation_id = self.fiscal_operation
        self._assert_line_has_operation(order.order_line)

    def test_order_changes_its_operation(self):
        """A line that already has an operation keeps it."""
        order = self._create_order()
        other = self._other_operation()
        order.fiscal_operation_id = other
        self.assertEqual(order.order_line.fiscal_operation_id, self.fiscal_operation)

    def test_order_operation_removed_clears_the_lines(self):
        order = self._create_order()
        order.fiscal_operation_id = False
        self.assertFalse(order.order_line.fiscal_operation_id)

    def test_order_operation_removed_in_the_form(self):
        """The form still clears the lines when the order loses its operation."""
        order = self._create_order()
        with Form(order) as order_form:
            order_form.fiscal_operation_id = self.env["l10n_br_fiscal.operation"]
        self.assertFalse(order.order_line.fiscal_operation_id)

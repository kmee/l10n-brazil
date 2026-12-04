# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestContractLineFiscalOperation(TransactionCase):
    """A contract line without fiscal operation gets the one of the contract,
    even when it is not created through the form view."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.partner = cls.env.ref("l10n_br_base.res_partner_kmee")
        cls.fo_venda = cls.env.ref("l10n_br_fiscal.fo_venda")
        cls.fo_bonificacao = cls.env.ref("l10n_br_fiscal.fo_bonificacao")
        cls.product = cls.env.ref("l10n_br_fiscal.customized_development_sale")
        cls.today = fields.Date.context_today(cls.env["contract.contract"])

    def _line_vals(self, **kwargs):
        vals = {
            "product_id": self.product.id,
            "name": self.product.name,
            "quantity": 1.0,
            "uom_id": self.product.uom_id.id,
            "price_unit": 100.0,
            "recurring_rule_type": "monthly",
            "recurring_interval": 1,
            "recurring_invoicing_type": "pre-paid",
            "date_start": self.today,
            "recurring_next_date": self.today,
        }
        vals.update(kwargs)
        return vals

    def _create_contract(self, lines=1, **kwargs):
        vals = {
            "name": "Contract created by code",
            "partner_id": self.partner.id,
            "line_recurrence": True,
            "fiscal_operation_id": self.fo_venda.id,
            "contract_line_ids": [(0, 0, self._line_vals()) for _i in range(lines)],
        }
        vals.update(kwargs)
        return self.env["contract.contract"].create(vals)

    def test_operation_stays_precomputed(self):
        field = self.env["contract.line"]._fields["fiscal_operation_id"]
        self.assertTrue(field.precompute)

    def test_line_created_with_the_contract(self):
        contract = self._create_contract()
        line = contract.contract_line_ids
        self.assertEqual(line.fiscal_operation_id, self.fo_venda)
        self.assertTrue(line.fiscal_operation_line_id)
        self.assertTrue(line.fiscal_tax_ids)

    def test_line_added_to_existing_contract(self):
        contract = self._create_contract(lines=0)
        line = self.env["contract.line"].create(
            dict(self._line_vals(), contract_id=contract.id)
        )
        self.assertEqual(line.fiscal_operation_id, self.fo_venda)
        self.assertTrue(line.fiscal_operation_line_id)

    def test_operation_given_on_the_line_is_kept(self):
        contract = self._create_contract(lines=0)
        line = self.env["contract.line"].create(
            dict(
                self._line_vals(),
                contract_id=contract.id,
                fiscal_operation_id=self.fo_bonificacao.id,
            )
        )
        self.assertEqual(line.fiscal_operation_id, self.fo_bonificacao)

    def test_contract_gets_its_operation_after_the_lines(self):
        contract = self._create_contract(fiscal_operation_id=False)
        self.assertFalse(contract.contract_line_ids.fiscal_operation_id)
        contract.fiscal_operation_id = self.fo_venda
        self.assertEqual(contract.contract_line_ids.fiscal_operation_id, self.fo_venda)
        self.assertTrue(contract.contract_line_ids.fiscal_operation_line_id)

    def test_copy_of_contract(self):
        contract = self._create_contract()
        contract.contract_line_ids.fiscal_operation_id = False
        new_contract = contract.copy()
        self.assertEqual(
            new_contract.contract_line_ids.fiscal_operation_id, self.fo_venda
        )

    def test_invoice_of_contract_created_by_code(self):
        contract = self._create_contract()
        contract.recurring_create_invoice()
        invoice = contract._get_related_invoices()
        self.assertEqual(len(invoice), 1)
        self.assertEqual(invoice.fiscal_operation_id, self.fo_venda)
        inv_line = invoice.invoice_line_ids
        self.assertEqual(inv_line.fiscal_operation_id, self.fo_venda)
        self.assertTrue(inv_line.fiscal_operation_line_id)
        self.assertTrue(inv_line.fiscal_document_line_id)
        self.assertTrue(invoice.amount_total)

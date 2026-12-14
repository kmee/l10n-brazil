# Copyright (C) 2026-Today - KMEE (<https://kmee.com.br>).
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestOperationLineFiscalPosition(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.env = cls.env(
            context=dict(cls.env.context, allowed_company_ids=cls.company.ids)
        )
        cls.product = cls.env.ref("product.product_product_1")
        cls.abroad = cls.env["account.fiscal.position"].create(
            {
                "name": "Customer abroad",
                "company_id": cls.company.id,
                "auto_apply": True,
                "country_id": cls.env.ref("base.us").id,
            }
        )
        cls.operation = cls.env["l10n_br_fiscal.operation"].create(
            {
                "code": "TSTFP",
                "name": "Service by fiscal position",
                "fiscal_operation_type": "out",
                "fiscal_type": "sale",
            }
        )
        line_vals = {
            "fiscal_operation_id": cls.operation.id,
            "fiscal_operation_type": "out",
            "fiscal_type": "sale",
            "state": "approved",
        }
        cls.line_any = cls.env["l10n_br_fiscal.operation.line"].create(
            dict(line_vals, name="Any customer")
        )
        cls.line_abroad = (
            cls.env["l10n_br_fiscal.operation.line"]
            .with_company(cls.company)
            .create(
                dict(
                    line_vals,
                    name="Customer abroad",
                    fiscal_position_id=cls.abroad.id,
                )
            )
        )
        cls.partner_br = cls.env.ref("l10n_br_base.res_partner_cliente1_sp")
        cls.partner_us = cls.env["res.partner"].create(
            {
                "name": "Customer in the United States",
                "is_company": True,
                "country_id": cls.env.ref("base.us").id,
            }
        )

    def _line(self, partner):
        return self.operation.with_company(self.company).line_definition(
            self.company, partner, self.product
        )

    def test_line_by_automatic_fiscal_position(self):
        """The customer abroad gets the line of its automatic fiscal position,
        even though the position is not set on the customer"""
        self.assertFalse(self.partner_us.property_account_position_id)
        self.assertEqual(self._line(self.partner_us), self.line_abroad)

    def test_line_without_fiscal_position(self):
        """A customer without that fiscal position gets the line for any one"""
        self.assertEqual(self._line(self.partner_br), self.line_any)

    def test_line_by_fiscal_position_on_partner(self):
        """The fiscal position set on the customer keeps working"""
        self.partner_br.with_company(
            self.company
        ).property_account_position_id = self.abroad
        self.assertEqual(self._line(self.partner_br), self.line_abroad)

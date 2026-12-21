# Copyright 2023 Akretion - Renato Lima <renato.lima@akretion.com.br>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import Command
from odoo.tests import TransactionCase, tagged

from .tools import load_fiscal_fixture_files


@tagged("post_install", "-at_install")
class TestTaxBenefit(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        load_fiscal_fixture_files(cls.env)
        cls.nfe_tax_benefit = cls.env.ref("l10n_br_fiscal.demo_nfe_tax_benefit")
        cls.tax_benefit = cls.env["l10n_br_fiscal.tax.definition"].create(
            {
                "icms_regulation_id": cls.env.ref(
                    "l10n_br_fiscal.tax_icms_regulation"
                ).id,
                "tax_group_id": cls.env.ref("l10n_br_fiscal.tax_group_icms").id,
                "code": "SP810001",
                "name": "TAX BENEFIT DEMO",
                "description": "TAX BENEFIT DEMO",
                "benefit_type": "1",
                "is_benefit": True,
                "is_taxed": True,
                "is_debit_credit": True,
                "custom_tax": True,
                "tax_id": cls.env.ref("l10n_br_fiscal.tax_icms_12_red_26_57").id,
                "cst_id": cls.env.ref("l10n_br_fiscal.cst_icms_20").id,
                "state_from_id": cls.env.ref("base.state_br_sp").id,
                "state_to_ids": [Command.set(cls.env.ref("base.state_br_mg").ids)],
                "ncms": "73269090",
                "ncm_ids": [
                    Command.set(cls.env.ref("l10n_br_fiscal.ncm_73269090").ids)
                ],
                "state": "approved",
            }
        )
        # force update
        cls.nfe_tax_benefit.fiscal_line_ids._compute_fiscal_tax_ids()

    def test_nfe_tax_benefit(self):
        """Test NFe with tax benefit."""
        for line in self.nfe_tax_benefit.fiscal_line_ids:
            self.assertEqual(
                line.icms_tax_benefit_id,
                self.tax_benefit,
                "Document line must have tax benefit",
            )

    def test_nfe_tax_benefit_cleared_when_profile_replaces_icms(self):
        """The benefit does not outlive the ICMS tax it was granted for.

        The partner profile replaces the ICMS of the benefit (CST 20) by a
        plain one (CST 00): the cBenef of the benefit would go with a CST that
        does not admit it (SEFAZ rejection 928), so the line must lose it.
        """
        profile = self.env["l10n_br_fiscal.partner.profile"].create(
            {
                "code": "TBEN",
                "name": "Profile without benefit",
                "default": False,
                "is_company": True,
            }
        )
        line = self.nfe_tax_benefit.fiscal_line_ids[0]
        self.assertEqual(line.icms_tax_benefit_id, self.tax_benefit)
        line.partner_id.fiscal_profile_id = profile
        self.env["l10n_br_fiscal.tax.definition"].create(
            {
                "fiscal_profile_id": profile.id,
                "tax_group_id": self.env.ref("l10n_br_fiscal.tax_group_icms").id,
                "code": "TBEN-00",
                "name": "ICMS without benefit",
                "tax_id": self.env.ref("l10n_br_fiscal.tax_icms_12").id,
                "cst_id": self.env.ref("l10n_br_fiscal.cst_icms_00").id,
                "state": "approved",
            }
        )

        line._compute_fiscal_tax_ids()

        self.assertEqual(line.icms_tax_id, self.env.ref("l10n_br_fiscal.tax_icms_12"))
        self.assertFalse(
            line.icms_tax_benefit_id,
            "The benefit must be cleared when the ICMS stops being the benefit's",
        )
        self.assertFalse(line.icms_tax_benefit_code)

    def test_nfe_tax_benefit_kept_by_other_tax_groups(self):
        """A definition of another tax group (ICMS ST) leaves the benefit alone."""
        line = self.nfe_tax_benefit.fiscal_line_ids[0]
        mapping_result = {"icms_tax_benefit_id": self.tax_benefit.id}
        icmsst_definition = self.env["l10n_br_fiscal.tax.definition"].new(
            {
                "tax_group_id": self.env.ref("l10n_br_fiscal.tax_group_icmsst").id,
                "is_benefit": False,
            }
        )
        line.fiscal_operation_line_id._build_mapping_result_icms(
            mapping_result, icmsst_definition
        )
        self.assertEqual(mapping_result["icms_tax_benefit_id"], self.tax_benefit.id)

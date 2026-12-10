# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tools import DotDict, float_compare

from ..constants.fiscal import FINAL_CUSTOMER_YES
from ..constants.icms import ICMS_ORIGIN_DEFAULT
from .tools import load_fiscal_fixture_files


@tagged("post_install", "-at_install")
class TestTaxIbsMunicipalSplit(TransactionCase):
    """The IBS tax carries the municipal part of its rate and the engine splits
    the IBS value of the line in the state and the municipal ones: 2026 is all
    state (0.1%, LC 214/2025 art. 343) and 2027 and 2028 are 0.05% state plus
    0.05% municipal (art. 344). Which tax applies is chosen by the tax
    definitions with a start and an end date, so no rate is hard coded."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        load_fiscal_fixture_files(cls.env)
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.currency = cls.company.currency_id
        cls.Tax = cls.env["l10n_br_fiscal.tax"]
        # 2026: the whole IBS is the state one
        cls.tax_2026 = cls.env.ref("l10n_br_fiscal.tax_ibs_0_1")
        # 2027 and 2028: half state, half municipal
        cls.tax_2027 = cls._create_ibs_tax("IBS 0,05% UF + 0,05% Mun", 0.10, 0.05)

    @classmethod
    def _create_ibs_tax(cls, name, percent, mun_percent, percent_reduction=0.0):
        return cls.Tax.create(
            {
                "name": name,
                "tax_group_id": cls.env.ref("l10n_br_fiscal.tax_group_ibs").id,
                "percent_amount": percent,
                "percent_reduction": percent_reduction,
                "percent_debit_credit": 0.0,
                "value_amount": 0.0,
                "icmsst_mva_percent": 0.0,
                "icmsst_value": 0.0,
                "ibs_mun_percent": mun_percent,
                "cst_in_id": cls.env.ref("l10n_br_fiscal.cst_ibs_000").id,
                "cst_out_id": cls.env.ref("l10n_br_fiscal.cst_ibs_000").id,
            }
        )

    def _compute_taxes(self, tax, base):
        """Taxes of a line of price ``base`` that has only this tax: the base
        of the tax is then the price."""
        return tax.compute_taxes(
            company=self.company,
            partner=self.env.ref("l10n_br_base.res_partner_cliente5_pe"),
            product=self.env.ref("product.product_product_12"),
            price_unit=base,
            quantity=1.0,
            uom_id=self.env.ref("uom.product_uom_unit"),
            fiscal_price=base,
            fiscal_quantity=1.0,
            uot_id=self.env.ref("uom.product_uom_unit"),
            ncm=self.env.ref("l10n_br_fiscal.ncm_72132000"),
            nbs=False,
            nbm=False,
            cest=False,
            operation_line=self.env.ref("l10n_br_fiscal.fo_venda_venda"),
            cfop=self.env.ref("l10n_br_fiscal.cfop_6101"),
            icms_origin=ICMS_ORIGIN_DEFAULT,
            ind_final=FINAL_CUSTOMER_YES,
        )["taxes"]

    def _compute_ibs(self, tax, base):
        return self._compute_taxes(tax, base)["ibs"]

    def test_state_and_municipal_values_of_2027(self):
        """Base 164,000.00 (the 2027 price without PIS and COFINS): IBS 164.00
        split in 82.00 state and 82.00 municipal"""
        ibs = self._compute_ibs(self.tax_2027, 164000.00)
        self.assertEqual(ibs["base"], 164000.00)
        self.assertEqual(ibs["percent_amount"], 0.10)
        self.assertEqual(ibs["tax_value"], 164.00)
        self.assertEqual(ibs["ibs_mun_percent"], 0.05)
        self.assertEqual(ibs["ibs_mun_value"], 82.00)

    def test_2026_tax_is_all_state(self):
        """The 0.1% tax of 2026 has no municipal part: nothing changes"""
        ibs = self._compute_ibs(self.tax_2026, 164000.00)
        self.assertEqual(ibs["tax_value"], 164.00)
        self.assertEqual(ibs["ibs_mun_percent"], 0.0)
        self.assertEqual(ibs["ibs_mun_value"], 0.0)

    def test_the_total_is_the_same_whether_it_is_split_or_not(self):
        """The split never changes the IBS of the line: the accounting, the
        totals and the 2026 documents stay as they are"""
        for base in (0.01, 1268.40, 7508.40, 164000.00, 2000000.00):
            with self.subTest(base=base):
                self.assertEqual(
                    self._compute_ibs(self.tax_2027, base)["tax_value"],
                    self._compute_ibs(self.tax_2026, base)["tax_value"],
                )

    def test_odd_cent_goes_to_the_municipality_and_the_parts_add_up(self):
        """Base 7,508.40: IBS 7.51 cannot be halved. The municipal part is the
        rounded half (3.76) and the state one is what is left (3.75), so the
        two add up to the IBS of the line (rule UB54a-10)"""
        ibs = self._compute_ibs(self.tax_2027, 7508.40)
        self.assertEqual(ibs["tax_value"], 7.51)
        self.assertEqual(ibs["ibs_mun_value"], 3.76)
        self.assertEqual(
            float_compare(
                ibs["tax_value"] - ibs["ibs_mun_value"],
                3.75,
                precision_rounding=self.currency.rounding,
            ),
            0,
        )

    def test_rounding_of_a_small_base(self):
        """Base 1,268.40: 1.27 in total. Computing each part alone would give
        0.63 + 0.63 = 1.26 and would change the IBS of the line"""
        ibs = self._compute_ibs(self.tax_2027, 1268.40)
        self.assertEqual(ibs["tax_value"], 1.27)
        self.assertEqual(ibs["ibs_mun_value"], 0.64)

    def test_each_part_stays_in_the_sefaz_tolerance(self):
        """Rules UB35-10 and UB54-10 accept 0.01 more or less than base x
        rate for each part, and UB54a-10 asks the two to add up to the IBS
        of the item: checked for every base from 0.01 to 2,000.00 (step 0.03)"""
        tolerance = 0.01 + 1e-9
        rate = self.tax_2027.ibs_mun_percent / 100
        for cents in range(1, 200001, 3):
            base = cents / 100
            total = self.currency.round(base * self.tax_2027.percent_amount / 100)
            mun = self.Tax._compute_ibs_municipal(
                self.tax_2027,
                {"percent_amount": self.tax_2027.percent_amount, "tax_value": total},
                company=self.company,
            )["ibs_mun_value"]
            uf = self.currency.round(total - mun)
            self.assertAlmostEqual(uf + mun, total, places=2, msg=f"base {base}")
            self.assertLessEqual(abs(uf - base * rate), tolerance, f"UF, base {base}")
            self.assertLessEqual(abs(mun - base * rate), tolerance, f"Mun, base {base}")

    def test_rate_reduction_reduces_both_parts(self):
        """The reduction of the cClassTrib applies to the rate: both parts
        keep their share of the reduced IBS (60%: 0.04% = 0.02% + 0.02%)"""
        tax = self._create_ibs_tax("IBS 2027 reduced 60%", 0.10, 0.05, 60.0)
        ibs = self._compute_ibs(tax, 7508.40)
        self.assertEqual(ibs["base"], 7508.40)
        self.assertEqual(ibs["tax_value"], 3.00)
        self.assertEqual(ibs["ibs_mun_percent"], 0.05)
        self.assertEqual(ibs["ibs_mun_value"], 1.50)

    def test_other_rates_are_configured_not_coded(self):
        """From 2029 on each state and municipality sets its own rate: any
        split is a tax record, here 0.07% state and 0.03% municipal"""
        tax = self._create_ibs_tax("IBS 0,07% UF + 0,03% Mun", 0.10, 0.03)
        ibs = self._compute_ibs(tax, 100000.00)
        self.assertEqual(ibs["tax_value"], 100.00)
        self.assertEqual(ibs["ibs_mun_value"], 30.00)

    def test_municipal_percent_cannot_exceed_the_rate(self):
        with self.assertRaises(ValidationError):
            self.tax_2027.ibs_mun_percent = 0.11
        with self.assertRaises(ValidationError):
            self.tax_2027.ibs_mun_percent = -0.01

    def test_municipal_percent_only_in_ibs_taxes(self):
        with self.assertRaises(ValidationError):
            self.env.ref("l10n_br_fiscal.tax_cbs_0_9").ibs_mun_percent = 0.05

    def test_non_ibs_taxes_have_no_municipal_part(self):
        """The CBS, which has no municipal part, is not touched"""
        cbs = self._compute_taxes(self.env.ref("l10n_br_fiscal.tax_cbs_0_9"), 1000.0)
        self.assertEqual(cbs["cbs"]["tax_value"], 9.00)
        self.assertEqual(cbs["cbs"]["ibs_mun_value"], 0.0)

    def _ibscbs_binding(self, **ibs_groups):
        """The XML IBSCBS group, as the document parser yields it."""
        return DotDict(
            {
                "CST": "000",
                "cClassTrib": "000001",
                "gIBSCBS": {
                    "vBC": "164000.00",
                    "gCBS": {"pCBS": "10.4000", "vCBS": "17056.00"},
                    **ibs_groups,
                },
            }
        )

    def test_import_ibscbs_reads_the_municipal_ibs(self):
        """The IBS of an imported line is the state one plus the municipal
        one, which is kept apart, and the tax found is the one with the same
        split"""
        vals = {}
        tax_ids = self.env["l10n_br_fiscal.document.line"]._add_imported_ibscbs_vals(
            self._ibscbs_binding(
                gIBSUF={"pIBSUF": "0.0500", "vIBSUF": "82.00"},
                gIBSMun={"pIBSMun": "0.0500", "vIBSMun": "82.00"},
            ),
            vals,
        )
        self.assertEqual(vals["ibs_percent"], 0.10)
        self.assertEqual(vals["ibs_value"], 164.00)
        self.assertEqual(vals["ibs_mun_percent"], 0.05)
        self.assertEqual(vals["ibs_mun_value"], 82.00)
        self.assertEqual(vals["ibs_tax_id"], self.tax_2027.id)
        self.assertIn(self.tax_2027.id, tax_ids)

    def test_import_ibscbs_without_municipal_ibs_is_the_state_one(self):
        """A 2026 document: all the IBS is the state one, as before"""
        vals = {}
        self.env["l10n_br_fiscal.document.line"]._add_imported_ibscbs_vals(
            self._ibscbs_binding(
                gIBSUF={"pIBSUF": "0.1000", "vIBSUF": "164.00"},
                gIBSMun={"pIBSMun": "0.0000", "vIBSMun": "0.00"},
            ),
            vals,
        )
        self.assertEqual(vals["ibs_percent"], 0.10)
        self.assertEqual(vals["ibs_value"], 164.00)
        self.assertEqual(vals["ibs_mun_percent"], 0.0)
        self.assertEqual(vals["ibs_mun_value"], 0.0)
        self.assertEqual(vals["ibs_tax_id"], self.tax_2026.id)


@tagged("post_install", "-at_install")
class TestIbsMunicipalSplitByDate(TransactionCase):
    """The tax definitions with dates choose, for the date of the document,
    the IBS tax with or without the municipal part: the line gets the split
    from the engine, as the other tax fields."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        load_fiscal_fixture_files(cls.env)
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.env.user.company_ids |= cls.company
        cls.env.user.company_id = cls.company
        cls.partner = cls.env.ref("l10n_br_base.res_partner_cliente1_sp")
        # fiscal type 00 (goods for resale), so that an operation line matches
        cls.product = cls.env["product.product"].create(
            {"name": "Test Product", "list_price": 100.0, "fiscal_type": "00"}
        )
        cls.fiscal_operation = cls.env.ref("l10n_br_fiscal.fo_venda")
        ibs_group = cls.env.ref("l10n_br_fiscal.tax_group_ibs")
        cls.tax_2026 = cls.env.ref("l10n_br_fiscal.tax_ibs_0_1")
        cls.tax_2027 = cls.env["l10n_br_fiscal.tax"].create(
            {
                "name": "IBS 0,05% UF + 0,05% Mun",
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
        for operation_line in cls.fiscal_operation.line_ids:
            cls._create_definition(
                operation_line, ibs_group, cls.tax_2026, date_end="2026-12-31 23:59:59"
            )
            cls._create_definition(
                operation_line,
                ibs_group,
                cls.tax_2027,
                date_start="2027-01-01 00:00:00",
            )

    @classmethod
    def _create_definition(cls, operation_line, group, tax, **dates):
        return cls.env["l10n_br_fiscal.tax.definition"].create(
            {
                "code": f"IBS{tax.id}"[:8],
                "name": tax.name,
                "tax_group_id": group.id,
                "tax_id": tax.id,
                "fiscal_operation_line_id": operation_line.id,
                "state": "approved",
                **dates,
            }
        )

    def _create_line(self, document_date):
        document = self.env["l10n_br_fiscal.document"].create(
            {
                "company_id": self.company.id,
                "partner_id": self.partner.id,
                "document_type_id": self.env.ref("l10n_br_fiscal.document_55").id,
                "fiscal_operation_id": self.fiscal_operation.id,
                "document_date": document_date,
            }
        )
        return self.env["l10n_br_fiscal.document.line"].create(
            {
                "document_id": document.id,
                "company_id": self.company.id,
                "partner_id": self.partner.id,
                "fiscal_operation_type": document.fiscal_operation_type,
                "fiscal_operation_id": self.fiscal_operation.id,
                "product_id": self.product.id,
                "quantity": 1.0,
                "price_unit": 7508.40,
            }
        )

    def test_document_of_2026_has_no_municipal_ibs(self):
        line = self._create_line("2026-12-15 12:00:00")
        self.assertEqual(line.ibs_tax_id, self.tax_2026)
        self.assertTrue(line.ibs_value)
        self.assertEqual(line.ibs_mun_percent, 0.0)
        self.assertEqual(line.ibs_mun_value, 0.0)

    def test_document_of_2027_splits_the_ibs(self):
        line = self._create_line("2027-03-10 12:00:00")
        self.assertEqual(line.ibs_tax_id, self.tax_2027)
        self.assertEqual(line.ibs_percent, 0.10)
        self.assertEqual(line.ibs_mun_percent, 0.05)
        self.assertTrue(line.ibs_value)
        # the municipal half, rounded; the state one is the rest
        self.assertEqual(
            line.ibs_mun_value,
            self.company.currency_id.round(line.ibs_value / 2),
        )

    def test_the_ibs_of_the_line_is_the_same_in_both_years(self):
        """The split only tells how the IBS is shared: the IBS of the line is
        the same with or without it"""
        self.assertEqual(
            self._create_line("2026-12-15 12:00:00").ibs_value,
            self._create_line("2027-03-10 12:00:00").ibs_value,
        )

    def test_changing_the_document_date_maps_the_line_again(self):
        line = self._create_line("2026-12-15 12:00:00")
        self.assertEqual(line.ibs_mun_value, 0.0)
        line.document_id.document_date = "2027-03-10 12:00:00"
        line.document_id._onchange_document_date()
        self.assertEqual(line.ibs_tax_id, self.tax_2027)
        self.assertTrue(line.ibs_mun_value)

# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import date, datetime, time, timedelta

from odoo import Command
from odoo.tests import TransactionCase, tagged

from ..constants.fiscal import TAX_FRAMEWORK_NORMAL
from .tools import load_fiscal_fixture_files

# Reference instants are naive UTC datetimes, as the document date is stored.
# The company timezone is America/Sao_Paulo (UTC-3), so the first instant of
# 2027-01-01 there is 03:00 UTC and 2026-12-31 23:30 there is 02:30 UTC.
LAST_HALF_HOUR_OF_2026 = datetime(2027, 1, 1, 2, 30)
FIRST_INSTANT_OF_2027 = datetime(2027, 1, 1, 3, 0)
NOON_2026_12_31 = datetime(2026, 12, 31, 15, 0)
NOON_2027_01_01 = datetime(2027, 1, 1, 15, 0)

PIS_COFINS_DOMAINS = ("pis", "cofins")


class PisCofinsFallbackCase(TransactionCase):
    """Fixtures shared by the PIS/COFINS fallback tests."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        load_fiscal_fixture_files(cls.env)
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.company.partner_id.tz = "America/Sao_Paulo"
        cls.company.tax_framework = TAX_FRAMEWORK_NORMAL
        cls.tax_pis_1_65 = cls.env.ref("l10n_br_fiscal.tax_pis_1_65")
        cls.tax_cofins_7_6 = cls.env.ref("l10n_br_fiscal.tax_cofins_7_6")
        cls.tax_pis_seminc = cls.env.ref("l10n_br_fiscal.tax_pis_seminc")
        cls.tax_cofins_seminc = cls.env.ref("l10n_br_fiscal.tax_cofins_seminc")
        cls.tax_pis_outros = cls.env.ref("l10n_br_fiscal.tax_pis_outros")
        cls.tax_cofins_outros = cls.env.ref("l10n_br_fiscal.tax_cofins_outros")
        cls.ncm = cls.env["l10n_br_fiscal.ncm"].create(
            {"code": "99999999", "name": "NCM without PIS/COFINS CT"}
        )
        # the company regime is the only PIS/COFINS source of the company
        cls.pis_cofins_group_ids = (
            cls.env.ref("l10n_br_fiscal.tax_group_pis")
            | cls.env.ref("l10n_br_fiscal.tax_group_cofins")
        ).ids
        company_definitions = cls.company.tax_definition_ids.filtered(
            lambda d: d.tax_group_id.id in cls.pis_cofins_group_ids
        )
        company_definitions.action_draft()
        company_definitions.unlink()

    def _company_regime(self, **dates):
        """Non cumulative regime (1,65% / 7,6%) as the company regime."""
        regime = self.env["l10n_br_fiscal.tax.pis.cofins"].create(
            {
                "code": "test-company",
                "name": "Test company PIS/COFINS regime",
                "piscofins_type": "company",
                "tax_pis_id": self.tax_pis_1_65.id,
                "tax_cofins_id": self.tax_cofins_7_6.id,
                **dates,
            }
        )
        self.company.piscofins_id = regime
        return regime

    def _ncm_ct(self, tax_pis, tax_cofins, **dates):
        ct = self.env["l10n_br_fiscal.tax.pis.cofins"].create(
            {
                "code": "test-ncm",
                "name": "Test NCM PIS/COFINS",
                "piscofins_type": "ncm",
                "tax_pis_id": tax_pis.id,
                "tax_cofins_id": tax_cofins.id,
                **dates,
            }
        )
        self.ncm.piscofins_ids = [Command.link(ct.id)]
        return ct

    def _build(self, reference_date=None):
        """PIS/COFINS taxes ``_build_mapping_result_piscofins`` puts in the
        mapping result for ``self.ncm``."""
        mapping_result = {"taxes": {}}
        self.env["l10n_br_fiscal.operation.line"].new(
            {}
        )._build_mapping_result_piscofins(
            mapping_result, self.company, self.ncm, reference_date=reference_date
        )
        return mapping_result["taxes"]

    def _assert_company_regime(self, taxes):
        self.assertEqual(taxes.get("pis"), self.tax_pis_1_65)
        self.assertEqual(taxes.get("cofins"), self.tax_cofins_7_6)

    def _assert_no_piscofins(self, taxes):
        self.assertEqual(
            {domain: taxes.get(domain) for domain in PIS_COFINS_DOMAINS},
            {domain: None for domain in PIS_COFINS_DOMAINS},
        )


@tagged("post_install", "-at_install")
class TestPisCofinsCompanyRegimeValidity(PisCofinsFallbackCase):
    """The company regime (``company.piscofins_id``) is the fallback of an NCM
    without a valid PIS/COFINS CT table. It has its own ``date_start`` and
    ``date_end`` (the LC 214/2025 sunset closes it on 2026-12-31), which must
    be checked against the date of the document, never against now()."""

    def test_company_regime_without_dates_always_applies(self):
        self._company_regime()
        self._assert_company_regime(self._build(NOON_2026_12_31))
        self._assert_company_regime(self._build(NOON_2027_01_01))
        self._assert_company_regime(self._build())

    def test_company_regime_applies_through_the_last_day_of_2026(self):
        self._company_regime(date_end=date(2026, 12, 31))
        self._assert_company_regime(self._build(NOON_2026_12_31))
        # 23:30 in Brasilia is already 2027-01-01 in UTC
        self._assert_company_regime(self._build(LAST_HALF_HOUR_OF_2026))

    def test_company_regime_does_not_apply_from_2027(self):
        self._company_regime(date_end=date(2026, 12, 31))
        self._assert_no_piscofins(self._build(FIRST_INSTANT_OF_2027))
        self._assert_no_piscofins(self._build(NOON_2027_01_01))

    def test_company_regime_reference_is_the_document_not_today(self):
        """A regime closed in the past still applies to a document dated
        before it was closed, and does not apply to a document of today."""
        today = date.today()
        self._company_regime(date_end=today - timedelta(days=30))
        old_document = datetime.combine(today - timedelta(days=60), time(15, 0))
        self._assert_company_regime(self._build(old_document))
        self._assert_no_piscofins(self._build())

    def test_company_regime_not_yet_valid_on_the_document_date(self):
        """A regime that starts in the future applies to a document dated
        after its start, even if that date has not come yet."""
        today = date.today()
        self._company_regime(date_start=today + timedelta(days=30))
        future_document = datetime.combine(today + timedelta(days=60), time(15, 0))
        self._assert_company_regime(self._build(future_document))
        self._assert_no_piscofins(self._build(datetime.combine(today, time(15, 0))))

    def test_expired_ncm_ct_and_expired_company_regime_define_nothing(self):
        self._company_regime(date_end=date(2026, 12, 31))
        self._ncm_ct(
            self.tax_pis_outros, self.tax_cofins_outros, date_end=date(2026, 12, 31)
        )
        taxes = self._build(NOON_2026_12_31)
        self.assertEqual(taxes.get("pis"), self.tax_pis_outros)
        self.assertEqual(taxes.get("cofins"), self.tax_cofins_outros)
        self._assert_no_piscofins(self._build(NOON_2027_01_01))

    def test_single_valid_ncm_ct_still_wins_over_the_company_regime(self):
        self._company_regime()
        self._ncm_ct(self.tax_pis_outros, self.tax_cofins_outros)
        taxes = self._build(NOON_2026_12_31)
        self.assertEqual(taxes.get("pis"), self.tax_pis_outros)
        self.assertEqual(taxes.get("cofins"), self.tax_cofins_outros)

    def test_company_without_regime_defines_nothing(self):
        self.company.piscofins_id = False
        self._assert_no_piscofins(self._build(NOON_2026_12_31))


@tagged("post_install", "-at_install")
class TestPisCofinsFallbackInOperationLines(PisCofinsFallbackCase):
    """The same fallback seen through ``map_fiscal_taxes``: the operation
    lines whose 2026 definitions carry no PIS/COFINS (CFOP 5922 "Outros",
    5901 and 5916 "Sem Incidência") must not start to be taxed in 2027 by
    the company regime once their definitions end on 2026-12-31."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company.country_id = cls.env.ref("base.br")
        cls.company.state_id = cls.env.ref("base.state_br_sp")
        cls.company.icms_regulation_id = cls.env.ref(
            "l10n_br_fiscal.tax_icms_regulation"
        )
        cls.partner = cls.env.ref("l10n_br_base.res_partner_cliente1_sp")
        cls.partner.country_id = cls.env.ref("base.br")
        cls.partner.state_id = cls.env.ref("base.state_br_sp")
        cls.product = cls.env.ref("product.product_product_6")
        cls.product.ncm_id = cls.ncm
        cls.operation = cls.env.ref("l10n_br_fiscal.fo_venda")

    def _operation_line(self, cfop_xmlid, pis, cofins, **dates):
        cfop = self.env.ref(cfop_xmlid)
        line = self.env["l10n_br_fiscal.operation.line"].create(
            {
                "fiscal_operation_id": self.operation.id,
                "name": f"Test PIS/COFINS fallback {cfop.code}",
                "cfop_internal_id": cfop.id,
                "cfop_external_id": cfop.id,
                "cfop_export_id": cfop.id,
                "tax_icms_or_issqn": "icms",
                "state": "approved",
            }
        )
        for tax in (pis, cofins):
            self.env["l10n_br_fiscal.tax.definition"].create(
                {
                    "fiscal_operation_line_id": line.id,
                    "tax_group_id": tax.tax_group_id.id,
                    "custom_tax": True,
                    "tax_id": tax.id,
                    "cst_id": tax.cst_out_id.id,
                    "is_taxed": False,
                    "is_debit_credit": True,
                    "state": "approved",
                    **dates,
                }
            )
        return line

    def _map(self, operation_line, reference_date):
        return operation_line.map_fiscal_taxes(
            company=self.company,
            partner=self.partner,
            product=self.product,
            ncm=self.ncm,
            nbm=self.env["l10n_br_fiscal.nbm"],
            nbs=self.env["l10n_br_fiscal.nbs"],
            cest=self.env["l10n_br_fiscal.cest"],
            city_taxation_code=self.env["l10n_br_fiscal.city.taxation.code"],
            national_taxation_code=self.env["l10n_br_fiscal.national.taxation.code"],
            service_type=self.env["l10n_br_fiscal.service.type"],
            reference_date=reference_date,
        )["taxes"]

    def test_company_regime_fallback_ends_with_2026(self):
        """An NCM without CT, on an operation line that does not define
        PIS/COFINS: the company regime is the only source."""
        self._company_regime(date_end=date(2026, 12, 31))
        operation_line = self.env.ref("l10n_br_fiscal.fo_venda_venda")
        self._assert_company_regime(self._map(operation_line, NOON_2026_12_31))
        self._assert_no_piscofins(self._map(operation_line, NOON_2027_01_01))

    def test_operations_without_piscofins_in_2026_are_not_taxed_in_2027(self):
        """The 3 sign inversions found in the sweep of the output lines:
        0% PIS/COFINS in 2026, 1,65% / 7,6% in 2027."""
        self._company_regime(date_end=date(2026, 12, 31))
        cases = (
            # (CFOP, PIS, COFINS) as configured in 2026
            ("l10n_br_fiscal.cfop_5922", self.tax_pis_outros, self.tax_cofins_outros),
            ("l10n_br_fiscal.cfop_5901", self.tax_pis_seminc, self.tax_cofins_seminc),
            ("l10n_br_fiscal.cfop_5916", self.tax_pis_seminc, self.tax_cofins_seminc),
        )
        for cfop_xmlid, tax_pis, tax_cofins in cases:
            with self.subTest(cfop=cfop_xmlid):
                operation_line = self._operation_line(
                    cfop_xmlid, tax_pis, tax_cofins, date_end=date(2026, 12, 31)
                )
                taxes_2026 = self._map(operation_line, NOON_2026_12_31)
                self.assertEqual(taxes_2026.get("pis"), tax_pis)
                self.assertEqual(taxes_2026.get("cofins"), tax_cofins)
                taxes_2027 = self._map(operation_line, NOON_2027_01_01)
                self._assert_no_piscofins(taxes_2027)

    def test_2026_mapping_of_operation_lines_is_unchanged(self):
        """With no dates at all (the 2026 behavior) the fallback and the
        operation line definitions give what they always gave."""
        self._company_regime()
        operation_line = self._operation_line(
            "l10n_br_fiscal.cfop_5922", self.tax_pis_outros, self.tax_cofins_outros
        )
        for reference_date in (NOON_2026_12_31, NOON_2027_01_01, None):
            taxes = self._map(operation_line, reference_date)
            self.assertEqual(taxes.get("pis"), self.tax_pis_outros)
            self.assertEqual(taxes.get("cofins"), self.tax_cofins_outros)
        plain_line = self.env.ref("l10n_br_fiscal.fo_venda_venda")
        for reference_date in (NOON_2026_12_31, NOON_2027_01_01, None):
            self._assert_company_regime(self._map(plain_line, reference_date))

    def test_2027_company_definitions_hold_when_the_regime_ends(self):
        """The data of the turn of the year: the company regime and the
        company PIS/COFINS definitions end on 2026-12-31 (a draft one too) and
        "Sem Incidência" (CST 08) company definitions start on 2027-01-01."""
        self._company_regime(date_end=date(2026, 12, 31))
        definitions = self.env["l10n_br_fiscal.tax.definition"]
        for tax, dates, state in (
            (self.tax_pis_1_65, {"date_end": date(2026, 12, 31)}, "draft"),
            (self.tax_cofins_7_6, {"date_end": date(2026, 12, 31)}, "approved"),
            (self.tax_pis_seminc, {"date_start": date(2027, 1, 1)}, "approved"),
            (self.tax_cofins_seminc, {"date_start": date(2027, 1, 1)}, "approved"),
        ):
            definitions |= self.env["l10n_br_fiscal.tax.definition"].create(
                {
                    "type_in_out": "out",
                    "company_id": self.company.id,
                    "tax_group_id": tax.tax_group_id.id,
                    "custom_tax": True,
                    "tax_id": tax.id,
                    "cst_id": tax.cst_out_id.id,
                    "is_taxed": True,
                    "is_debit_credit": True,
                    "state": state,
                    **dates,
                }
            )
        operation_line = self.env.ref("l10n_br_fiscal.fo_venda_venda")
        taxes_2026 = self._map(operation_line, NOON_2026_12_31)
        self.assertEqual(taxes_2026.get("pis"), self.tax_pis_1_65)
        self.assertEqual(taxes_2026.get("cofins"), self.tax_cofins_7_6)
        taxes_2027 = self._map(operation_line, NOON_2027_01_01)
        self.assertEqual(taxes_2027.get("pis"), self.tax_pis_seminc)
        self.assertEqual(taxes_2027.get("cofins"), self.tax_cofins_seminc)

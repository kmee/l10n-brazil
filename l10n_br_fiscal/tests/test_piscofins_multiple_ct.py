# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import date

from odoo.tests import tagged

from .test_piscofins_fallback_validity import (
    FIRST_INSTANT_OF_2027,
    NOON_2026_12_31,
    PisCofinsFallbackCase,
)

LOGGER = "odoo.addons.l10n_br_fiscal.models.operation_line"


@tagged("post_install", "-at_install")
class TestPisCofinsNcmWithSeveralCT(PisCofinsFallbackCase):
    """NCM 2710.12.59 (gasoline) has two PIS/COFINS CT tables, both code 101:
    the ad valorem one from 2012-01-01 and the per cubic meter one from
    2023-06-29, none of them with an end date. The NCMs with several valid CT
    tables need explicit configuration: the resolution must not depend on the
    order of the records and must be the one of the NCMs without any CT (the
    company regime valid on the document date), which is what the image of
    PROD does, instead of silently defining no PIS/COFINS at all."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tax_pis_adval = cls.env.ref("l10n_br_fiscal.tax_pis_monofasico_5_08")
        cls.tax_cofins_adval = cls.env.ref("l10n_br_fiscal.tax_cofins_monofasico_23_44")
        cls.tax_pis_m3 = cls.env.ref("l10n_br_fiscal.tax_pis_value_141_10")
        cls.tax_cofins_m3 = cls.env.ref("l10n_br_fiscal.tax_cofins_value_651_40")

    def _gasoline_cts(self, old_date_end=False):
        old_ct = self._ncm_ct(
            self.tax_pis_adval,
            self.tax_cofins_adval,
            date_start=date(2012, 1, 1),
            date_end=old_date_end,
        )
        new_ct = self._ncm_ct(
            self.tax_pis_m3, self.tax_cofins_m3, date_start=date(2023, 6, 29)
        )
        return old_ct, new_ct

    def test_two_valid_ct_fall_back_to_the_company_regime(self):
        self._company_regime()
        self._gasoline_cts()
        self.assertEqual(len(self.ncm.piscofins_ids), 2)
        with self.assertLogs(LOGGER, level="WARNING") as logs:
            taxes = self._build(NOON_2026_12_31)
        self._assert_company_regime(taxes)
        self.assertIn(self.ncm.code, "\n".join(logs.output))

    def test_two_valid_ct_with_the_company_regime_closed_define_nothing(self):
        """2027 with the company regime ended and no CT closed: there is no
        configuration to apply, and the NCM does not get the company regime."""
        self._company_regime(date_end=date(2026, 12, 31))
        self._gasoline_cts()
        with self.assertLogs(LOGGER, level="WARNING"):
            taxes = self._build(FIRST_INSTANT_OF_2027)
        self._assert_no_piscofins(taxes)

    def test_old_ct_closed_leaves_the_current_one(self):
        """The data fix of the CF-08 script: with the 2012 table ended on
        2023-06-28 exactly one table is valid on each date."""
        self._company_regime()
        self._gasoline_cts(old_date_end=date(2023, 6, 28))
        taxes = self._build(NOON_2026_12_31)
        self.assertEqual(taxes.get("pis"), self.tax_pis_m3)
        self.assertEqual(taxes.get("cofins"), self.tax_cofins_m3)
        # before the 2023 table starts only the old one is valid
        taxes = self._build(date(2023, 1, 10))
        self.assertEqual(taxes.get("pis"), self.tax_pis_adval)
        self.assertEqual(taxes.get("cofins"), self.tax_cofins_adval)

    def test_single_valid_ct_does_not_log_a_warning(self):
        self._company_regime()
        self._gasoline_cts(old_date_end=date(2023, 6, 28))
        with self.assertNoLogs(LOGGER, level="WARNING"):
            self._build(NOON_2026_12_31)

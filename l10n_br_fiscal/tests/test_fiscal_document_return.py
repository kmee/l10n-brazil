# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from erpbrasil.base.fiscal.edoc import ChaveEdoc
from freezegun import freeze_time

from odoo import Command
from odoo.tests import TransactionCase, tagged

from .tools import load_fiscal_fixture_files

ORIGIN_DATE = "2026-12-30 18:00:00"
RETURN_DATE = "2027-01-05 18:00:00"


@tagged("post_install", "-at_install")
class TestFiscalDocumentReturnReferenceDate(TransactionCase):
    """A return of a sale (or purchase) is mapped with the rules in force on
    the date of the document it returns, not on the date of the return
    (LC 214/2025 art. 17).

    The rule that changes with the date in these tests is the PIS/COFINS
    setup of the NCM, which stops being valid at the end of 2026, the same
    mechanism the CBS/IBS definitions use.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        load_fiscal_fixture_files(cls.env)
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.partner = cls.env.ref("l10n_br_base.res_partner_cliente1_sp")
        cls.product = cls.env.ref("product.product_product_6")
        cls.op_sale = cls.env.ref("l10n_br_fiscal.fo_venda")
        cls.doc55 = cls.env.ref("l10n_br_fiscal.document_55")
        cls.serie = cls.env.ref("l10n_br_fiscal.empresa_lc_document_55_serie_1")
        cls.tax_pis = cls.env.ref("l10n_br_fiscal.tax_pis_outros")
        cls.tax_cofins = cls.env.ref("l10n_br_fiscal.tax_cofins_outros")

        # PIS/COFINS set up on the NCM only until 2026-12-31; from 2027 the
        # company regime (a different tax) is the fallback.
        cls.ncm = cls.env["l10n_br_fiscal.ncm"].create(
            {"code": "99999998", "name": "Return reference date test NCM"}
        )
        cls.product.ncm_id = cls.ncm
        cls.old_piscofins = cls.env["l10n_br_fiscal.tax.pis.cofins"].create(
            {
                "code": "test-return-old",
                "name": "Test return, PIS/COFINS until 2026",
                "piscofins_type": "ncm",
                "tax_pis_id": cls.tax_pis.id,
                "tax_cofins_id": cls.tax_cofins.id,
                "ncms": cls.ncm.code,
                "date_end": "2026-12-31",
            }
        )
        cls.fallback_pis = cls.company.piscofins_id.tax_pis_id

    def _access_key(self, number, year_month="2612"):
        cnpj = "".join(c for c in self.company.partner_id.vat if c.isdigit())
        return ChaveEdoc(
            ano_mes=year_month,
            cnpj_cpf_emitente=cnpj,
            codigo_uf="35",
            forma_emissao=1,
            modelo_documento="55",
            numero_documento=str(number),
            numero_serie="1",
            validar=False,
        ).chave

    def _create_document(self, operation, date, **extra):
        with freeze_time(date):
            document = self.env["l10n_br_fiscal.document"].create(
                {
                    "company_id": self.company.id,
                    "partner_id": self.partner.id,
                    "fiscal_operation_id": operation.id,
                    "document_type_id": self.doc55.id,
                    "document_serie_id": self.serie.id,
                    "document_date": date,
                    "fiscal_operation_type": operation.fiscal_operation_type,
                    **extra,
                }
            )
            self.env["l10n_br_fiscal.document.line"].create(
                {
                    "document_id": document.id,
                    "name": "Item",
                    "product_id": self.product.id,
                    "uom_id": self.env.ref("uom.product_uom_unit").id,
                    "quantity": 1,
                    "price_unit": 100,
                    "fiscal_operation_type": operation.fiscal_operation_type,
                    "fiscal_operation_id": operation.id,
                }
            )
        return document

    def test_setup_discriminates_the_year(self):
        """Control: the test data really maps differently in 2026 and 2027."""
        self.assertNotEqual(self.fallback_pis, self.tax_pis)
        origin = self._create_document(self.op_sale, ORIGIN_DATE)
        self.assertEqual(origin.fiscal_line_ids.pis_tax_id, self.tax_pis)
        sale_2027 = self._create_document(self.op_sale, RETURN_DATE)
        self.assertEqual(sale_2027.fiscal_line_ids.pis_tax_id, self.fallback_pis)

    def test_create_return_maps_with_the_original_document_date(self):
        origin = self._create_document(self.op_sale, ORIGIN_DATE)
        with freeze_time(RETURN_DATE):
            returns = origin._create_return()
        line = returns.fiscal_line_ids
        self.assertEqual(len(line), 1, "The return must carry the original lines")
        self.assertEqual(line.pis_tax_id, self.tax_pis)
        self.assertEqual(line.cofins_tax_id, self.tax_cofins)
        self.assertEqual(
            line.fiscal_operation_id, self.op_sale.return_fiscal_operation_id
        )

    def test_create_return_copies_lines_and_references_the_original(self):
        origin = self._create_document(self.op_sale, ORIGIN_DATE)
        with freeze_time(RETURN_DATE):
            returns = origin._create_return()
        self.assertEqual(len(returns.fiscal_line_ids), len(origin.fiscal_line_ids))
        self.assertEqual(returns.fiscal_line_ids.product_id, self.product)
        self.assertEqual(returns.fiscal_line_ids.quantity, 1)
        self.assertEqual(returns.fiscal_line_ids.price_unit, 100)
        self.assertNotEqual(self.product.list_price, 100, "test needs another price")
        self.assertEqual(
            returns.fiscal_line_ids.pis_value, origin.fiscal_line_ids.pis_value
        )
        self.assertTrue(
            returns.fiscal_line_ids.cfop_id.code.startswith(("1", "2", "3")),
            "A sale return enters: the CFOP must be remapped to the return operation",
        )
        related = returns.document_related_ids
        self.assertEqual(len(related), 1)
        self.assertEqual(related.document_related_id, origin)
        self.assertEqual(related.document_type_id, origin.document_type_id)

    def test_create_return_puts_the_access_key_in_document_related(self):
        origin = self._create_document(self.op_sale, ORIGIN_DATE)
        key = self._access_key(1)
        origin.document_key = key
        with freeze_time(RETURN_DATE):
            returns = origin._create_return()
        self.assertEqual(returns.document_related_ids.document_key, key)

    def test_original_found_only_by_access_key(self):
        """The reference may be a typed key (e.g. a supplier NF-e imported
        earlier): the original is found in the database by that key."""
        origin = self._create_document(self.op_sale, ORIGIN_DATE)
        key = self._access_key(2)
        origin.document_key = key
        returns = self._create_document(
            self.op_sale.return_fiscal_operation_id,
            RETURN_DATE,
            document_related_ids=[
                Command.create(
                    {"document_type_id": self.doc55.id, "document_key": key}
                )
            ],
        )
        self.assertEqual(returns.fiscal_line_ids.pis_tax_id, self.tax_pis)

    def test_return_of_a_2027_sale_keeps_2027_rules(self):
        origin = self._create_document(self.op_sale, RETURN_DATE)
        with freeze_time("2027-02-10 18:00:00"):
            returns = origin._create_return()
        self.assertEqual(returns.fiscal_line_ids.pis_tax_id, self.fallback_pis)

    def test_return_without_reference_uses_its_own_date(self):
        returns = self._create_document(
            self.op_sale.return_fiscal_operation_id, RETURN_DATE
        )
        self.assertFalse(returns.document_related_ids)
        self.assertEqual(returns.fiscal_line_ids.pis_tax_id, self.fallback_pis)

    def test_only_returns_use_the_referenced_date(self):
        """A document that refers to another one but is not a return
        (finNFe different from 4) keeps its own date."""
        origin = self._create_document(self.op_sale, ORIGIN_DATE)
        sale = self._create_document(
            self.op_sale,
            RETURN_DATE,
            document_related_ids=[
                Command.create(
                    {
                        "document_type_id": self.doc55.id,
                        "document_related_id": origin.id,
                    }
                )
            ],
        )
        self.assertNotEqual(sale.edoc_purpose, "4")
        self.assertEqual(sale.fiscal_line_ids.pis_tax_id, self.fallback_pis)

    def test_line_without_document_has_no_reference_date(self):
        line = self.env["l10n_br_fiscal.document.line"].new({})
        self.assertFalse(line._get_fiscal_reference_date())

    def test_reference_added_after_the_lines_maps_again(self):
        """Lines first, original referenced afterwards (manual return)."""
        origin = self._create_document(self.op_sale, ORIGIN_DATE)
        returns = self._create_document(
            self.op_sale.return_fiscal_operation_id, RETURN_DATE
        )
        self.assertEqual(returns.fiscal_line_ids.pis_tax_id, self.fallback_pis)
        with freeze_time(RETURN_DATE):
            related = self.env["l10n_br_fiscal.document.related"].create(
                {
                    "document_id": returns.id,
                    "document_type_id": self.doc55.id,
                    "document_related_id": origin.id,
                }
            )
        self.assertEqual(returns.fiscal_line_ids.pis_tax_id, self.tax_pis)
        # removing the reference gives the own date back
        with freeze_time(RETURN_DATE):
            related.unlink()
        self.assertEqual(returns.fiscal_line_ids.pis_tax_id, self.fallback_pis)

    def test_access_key_typed_after_the_lines_maps_again(self):
        origin = self._create_document(self.op_sale, ORIGIN_DATE)
        key = self._access_key(3)
        origin.document_key = key
        returns = self._create_document(
            self.op_sale.return_fiscal_operation_id, RETURN_DATE
        )
        with freeze_time(RETURN_DATE):
            related = self.env["l10n_br_fiscal.document.related"].create(
                {"document_id": returns.id, "document_type_id": self.doc55.id}
            )
            related.document_key = key
        self.assertEqual(returns.fiscal_line_ids.pis_tax_id, self.tax_pis)

    def test_original_issued_at_the_end_of_the_year_in_brt(self):
        """31/12 23:30 BRT is 01/01 02:30 UTC and still 2026; 00:00 BRT is 2027."""
        late = self._create_document(self.op_sale, "2027-01-01 02:30:00")
        self.assertEqual(late.fiscal_line_ids.pis_tax_id, self.tax_pis)
        with freeze_time(RETURN_DATE):
            returns = late._create_return()
        self.assertEqual(returns.fiscal_line_ids.pis_tax_id, self.tax_pis)
        new_year = self._create_document(self.op_sale, "2027-01-01 03:00:00")
        self.assertEqual(new_year.fiscal_line_ids.pis_tax_id, self.fallback_pis)
        with freeze_time(RETURN_DATE):
            returns = new_year._create_return()
        self.assertEqual(returns.fiscal_line_ids.pis_tax_id, self.fallback_pis)

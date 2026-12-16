# Copyright 2025 - TODAY Akretion - Raphael Valyi <raphael.valyi@akretion.com>
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import base64
import os
import re
from datetime import timedelta
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import Form, TransactionCase

from odoo.addons import l10n_br_account_nfe
from odoo.addons.l10n_br_nfe.models.document_line import NFeLine

FIXTURE = os.path.join(
    l10n_br_account_nfe.__path__[0],
    "tests",
    "nfe",
    "35231149647316000169550010000661061151600085-nfe.xml",
)
FIXTURE_DEST = re.compile(rb"(<dest>\s*)<(?:CNPJ|CPF)>\d+</(?:CNPJ|CPF)>")
DUE_ACCOUNT_TYPES = ("asset_receivable", "liability_payable")


class NFeImportTest(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.user = cls.env["res.users"].create(
            {
                "name": "Because I am accountman!",
                "login": "accountman",
                "password": "accountman",
                "groups_id": [
                    Command.set(cls.env.user.groups_id.ids),
                    Command.link(cls.env.ref("account.group_account_manager").id),
                    Command.link(cls.env.ref("account.group_account_user").id),
                    Command.link(cls.env.ref("l10n_br_fiscal.group_user").id),
                    Command.link(cls.env.ref("l10n_br_nfe.group_manager").id),
                ],
            }
        )
        cls.user.partner_id.email = "accountman@test.com"
        companies = cls.env["res.company"].search([])
        cls.user.write(
            {
                "company_ids": [Command.set(companies.ids)],
                "company_id": cls.company.id,
            }
        )
        cls.env = cls.env(
            user=cls.user,
            context=dict(
                cls.env.context,
                tracking_disable=True,
                allowed_company_ids=[cls.company.id],
            ),
        )
        cls.operation = cls.env.ref("l10n_br_fiscal.fo_compras")

    def _xml(self, replace=()):
        with open(FIXTURE, "rb") as xml_file:
            content = xml_file.read()
        recipient = self.company.partner_id.cnpj_cpf_stripped
        content = FIXTURE_DEST.sub(rb"\1<CNPJ>%s</CNPJ>" % recipient.encode(), content)
        for old, new in replace:
            content = re.sub(old, new, content, flags=re.S)
        return content

    def _import(self, content):
        documents, errors, _warnings = self.env[
            "l10n_br_fiscal.document"
        ]._edi_import_files([("nfe.xml", content)])
        self.assertFalse(errors)
        return documents

    def _review(self, document):
        """What the user does on the lines: choose a product for each one."""
        document.fiscal_operation_id = self.operation
        for line in document.fiscal_line_ids:
            line._apply_import_depara(
                product=self.env["product.product"].create({"name": line.name}),
                uom=self.env["uom.uom"]._match_by_fiscal_code(line.partner_uom_code),
                fiscal_operation=self.operation,
            )

    def _generate(self, document):
        action = document.action_generate_invoice()
        return self.env["account.move"].browse(action["res_id"])

    def _payables(self, partner):
        return self.env["account.move.line"].search(
            [
                ("partner_id", "=", partner.id),
                ("account_id.account_type", "in", DUE_ACCOUNT_TYPES),
            ]
        )

    def _due_lines(self, move):
        return move.line_ids.filtered(
            lambda line: line.account_id.account_type in DUE_ACCOUNT_TYPES
        ).sorted("date_maturity")

    def test_import_in_nfe(self):
        document = self._import(self._xml())
        self._review(document)
        move = self._generate(document)

        self.assertEqual(move.partner_id.name, "FORNECEDER NFE DEMO LTDA")
        # v18 stores the CNPJ unformatted in vat (cnpj_cpf was removed).
        self.assertEqual(move.partner_id.vat, "04712500000107")
        self.assertEqual(move.partner_id.l10n_br_ie_code, "078016350838")
        self.assertEqual(
            move.document_type_id, self.env.ref("l10n_br_fiscal.document_55")
        )
        self.assertEqual(move.fiscal_operation_id, self.operation)
        self.assertEqual(move.document_number, "66106")
        self.assertEqual(
            move.document_key, "35231149647316000169550010000661061151600085"
        )

        self.assertAlmostEqual(move.amount_price_gross, 11975.96, places=2)
        self.assertAlmostEqual(move.amount_discount_value, 0, places=2)
        self.assertAlmostEqual(move.amount_untaxed, 11975.96, places=2)
        self.assertAlmostEqual(move.amount_tax, 132.14, places=2)
        self.assertAlmostEqual(move.amount_total, 12108.10, places=2)
        # one term per <dup>, with the declared date and amount
        terms = move.line_ids.filtered(lambda ln: ln.display_type == "payment_term")
        self.assertEqual(
            sorted((str(t.date_maturity), round(-t.balance, 2)) for t in terms),
            [("2026-12-09", 4035.63), ("2026-12-24", 4035.63), ("2027-01-08", 4036.84)],
        )

        self.assertEqual(len(move.invoice_line_ids), 4)
        line = move.invoice_line_ids[0]
        self.assertEqual(line.quantity, 70.1)
        self.assertAlmostEqual(line.price_unit, 58.0, places=2)
        self.assertAlmostEqual(line.price_subtotal, 4065.80, places=2)
        self.assertEqual(line.nfe40_xPed, "OC00589")
        self.assertEqual(line.icms_tax_id.id, self.ref("l10n_br_fiscal.tax_icms_12"))
        self.assertAlmostEqual(line.icms_value, 487.90, places=2)
        self.assertEqual(line.ipi_tax_id.id, self.ref("l10n_br_fiscal.tax_ipi_3_25"))
        self.assertAlmostEqual(line.ipi_value, 132.14, places=2)
        self.assertAlmostEqual(line.pis_value, 23.26, places=2)
        # the supplier declared CFOP 6101 (interstate sale); the de-para
        # recomputes the one of the company, the declared one is preserved
        doc_line = move.fiscal_document_id.fiscal_line_ids[0]
        self.assertEqual(doc_line.partner_cfop_id.code, "6101")
        self.assertNotEqual(doc_line.cfop_id.code, "6101")

    def test_installments_are_born_with_the_invoice_and_follow_the_duplicates(self):
        document = self._import(self._xml())
        self._review(document)
        self.assertFalse(self._payables(document.partner_id))
        self.assertFalse(document.move_ids)

        move = self._generate(document)

        due_lines = self._due_lines(move)
        self.assertEqual(due_lines, self._payables(document.partner_id))
        self.assertEqual(due_lines.mapped("credit"), [4035.63, 4035.63, 4036.84])
        self.assertEqual(
            [line.date_maturity.isoformat() for line in due_lines],
            ["2026-12-09", "2026-12-24", "2027-01-08"],
        )

    def test_the_bill_pays_the_total_of_the_file_and_is_posted(self):
        # the date of the file follows the month of the access key (2311)
        xml = self._xml(
            [
                (rb"<dhEmi>2026-11-09", b"<dhEmi>2023-11-09"),
                (rb"<dhSaiEnt>2026-11-09", b"<dhSaiEnt>2023-11-09"),
            ]
        )
        document = self._import(xml)
        self._review(document)

        move = self._generate(document)

        due_lines = self._due_lines(move)
        # the payables are the vNF of the file, on the due dates of its duplicates
        self.assertAlmostEqual(sum(due_lines.mapped("credit")), 12108.10, places=2)
        self.assertEqual(
            [line.date_maturity.isoformat() for line in due_lines],
            ["2026-12-09", "2026-12-24", "2027-01-08"],
        )
        self.assertAlmostEqual(move.amount_total, 12108.10, places=2)
        self.assertAlmostEqual(move.amount_total_signed, -12108.10, places=2)
        # the entry closes, so it can be posted
        self.assertAlmostEqual(sum(move.line_ids.mapped("balance")), 0.0, places=2)
        move.action_post()
        self.assertEqual(move.state, "posted")

    def test_installments_that_do_not_add_up_are_spread_by_their_weight(self):
        xml = self._xml(
            [(rb"<vDup>4035.63</vDup>", b"<vDup>1000.00</vDup>")],
        )
        document = self._import(xml)
        self._review(document)
        self.assertIn("installments add up", document.import_warning)

        due_lines = self._due_lines(self._generate(document))

        self.assertEqual(len(due_lines), 3)
        self.assertAlmostEqual(sum(due_lines.mapped("credit")), 12108.10, places=2)
        # declared 1000.00 + 1000.00 + 4036.84: the weight is kept
        self.assertAlmostEqual(
            due_lines[0].credit / due_lines[2].credit, 1000 / 4036.84, places=2
        )
        self.assertEqual(due_lines[0].credit, due_lines[1].credit)

    def test_import_incomplete_document_is_blocked(self):
        """A document with a line missing its product/uom/qty/price must not
        be importable into an account move (SPED data integrity)."""
        document = self._import(self._xml())
        self._review(document)
        # Break one line to simulate an unmatched product.
        document.fiscal_line_ids[0].product_id = False
        with self.assertRaises(UserError):
            document.action_generate_invoice()
        self.assertFalse(document.move_ids)

    def test_import_without_installments_uses_payment_term(self):
        """An NF-e that declares no duplicata must not lose the due dates
        given by the payment term chosen for the vendor bill."""
        payment_term = self.env["account.payment.term"].create(
            {
                "name": "Two installments",
                "line_ids": [
                    Command.create(
                        {"value": "percent", "value_amount": 50.0, "nb_days": 30}
                    ),
                    Command.create(
                        {"value": "percent", "value_amount": 50.0, "nb_days": 60}
                    ),
                ],
            }
        )
        document = self._import(self._xml([(rb"<cobr>.*?</cobr>", b"")]))
        self._review(document)
        self.assertFalse(document.nfe40_dup)
        move = self._generate(document)
        move.invoice_payment_term_id = payment_term

        due_lines = self._due_lines(move)
        self.assertEqual(
            due_lines.mapped("date_maturity"),
            [
                move.invoice_date + timedelta(days=30),
                move.invoice_date + timedelta(days=60),
            ],
        )
        # the terms split what the lines of the bill add up to: it closes
        self.assertAlmostEqual(sum(move.line_ids.mapped("balance")), 0.0, places=2)
        self.assertAlmostEqual(sum(due_lines.mapped("credit")), 12108.10, places=2)

    def test_upload_to_a_vendor_bill_imports_the_nfe_as_a_fiscal_document(self):
        attachment = self.env["ir.attachment"].create(
            {"name": "nfe.xml", "raw": self._xml()}
        )
        journal = self.env["account.journal"].search(
            [("type", "=", "purchase"), ("company_id", "=", self.company.id)], limit=1
        )

        action = journal.create_document_from_attachment([attachment.id])

        self.assertEqual(action["res_model"], "l10n_br_fiscal.document")
        document = self.env["l10n_br_fiscal.document"].browse(action["res_id"])
        self.assertEqual(
            document.document_key, "35231149647316000169550010000661061151600085"
        )
        self.assertTrue(document.imported_document)
        self.assertFalse(document.move_ids)
        self.assertFalse(self._payables(document.partner_id))

    # PIS/COFINS bases of the 4 lines of the file and the credit at
    # 1,65% / 7,6% on them
    PISCOFINS_BASES = (3577.90, 3026.50, 2421.20, 1513.25)
    PIS_CREDITS = (59.04, 49.94, 39.95, 24.97)
    COFINS_CREDITS = (271.92, 230.01, 184.01, 115.01)

    def _piscofins_file_content(
        self, pis_block=None, supplier_pis_rate=None, cofins_block=None
    ):
        file_path = os.path.join(
            l10n_br_account_nfe.__path__[0],
            "tests",
            "nfe",
            "35231149647316000169550010000661061151600085-nfe.xml",
        )
        with open(file_path, "rb") as file:
            file_content = file.read()
        if supplier_pis_rate:
            self.assertIn(b"<pPIS>0.6500</pPIS>", file_content)
            file_content = file_content.replace(
                b"<pPIS>0.6500</pPIS>", b"<pPIS>%s</pPIS>" % supplier_pis_rate
            )
        if pis_block:
            file_content, count = re.subn(
                rb"<PIS>.*?</PIS>", pis_block, file_content, flags=re.S
            )
            self.assertTrue(count)
        if cofins_block:
            file_content, count = re.subn(
                rb"<COFINS>.*?</COFINS>", cofins_block, file_content, flags=re.S
            )
            self.assertTrue(count)
        return file_content

    def _import_wizard(self, file_content, operation_xmlid="l10n_br_fiscal.fo_compras"):
        wizard = self.env["l10n_br_fiscal.document.import.wizard"].create({})
        with Form(wizard) as import_form:
            import_form.file = base64.b64encode(file_content)
            import_form.fiscal_operation_id = self.env.ref(operation_xmlid)
            import_form.allow_product_creation = True
        return wizard

    def _import_piscofins_move(self, file_content):
        action = self._import_wizard(file_content).action_import_and_open_move()
        return self.env["account.move"].browse(action["res_id"])

    def _import_piscofins_document(self, file_content, **kwargs):
        _binding, document = self._import_wizard(file_content, **kwargs)._import_edoc()
        return document

    def _set_non_cumulative_company(self, map_piscofins, company=None):
        """Turn the buyer into a non-cumulative (Lucro Real) company."""
        company = (company or self.company).sudo()
        company.tax_definition_ids.filtered(
            lambda d: d.tax_group_id
            in (
                self.env.ref("l10n_br_fiscal.tax_group_pis")
                | self.env.ref("l10n_br_fiscal.tax_group_cofins")
            )
        ).unlink()
        company.piscofins_id = self.env.ref(
            "l10n_br_fiscal.tax_pis_cofins_nao_columativo"
        )
        company.nfe_import_map_piscofins = map_piscofins

    def _assert_payable_is_document_total(self, move):
        payable = sum(
            move.line_ids.filtered(
                lambda line: line.display_type == "payment_term"
            ).mapped("credit")
        )
        self.assertAlmostEqual(move.amount_total, 12108.10, places=2)
        self.assertAlmostEqual(payable, 12108.10, places=2)

    def _booked_tax(self, move, tax_group_xmlid):
        fiscal_group = self.env.ref(tax_group_xmlid)
        return sum(
            move.line_ids.filtered(
                lambda line: line.tax_line_id.tax_group_id.fiscal_tax_group_id
                == fiscal_group
            ).mapped("balance")
        )

    def _assert_supplier_piscofins(self, lines):
        """The rates of the file (0,65% / 3%, CST 01) are kept."""
        pis_tax = self.env.ref("l10n_br_fiscal.tax_pis_0_65")
        cofins_tax = self.env.ref("l10n_br_fiscal.tax_cofins_3")
        self.assertEqual(lines.mapped("pis_tax_id"), pis_tax)
        self.assertEqual(lines.mapped("cofins_tax_id"), cofins_tax)
        self.assertEqual(lines.mapped("pis_cst_id.code"), ["01"])
        self.assertEqual(lines.mapped("pis_value"), [23.26, 19.67, 15.74, 9.84])
        self.assertAlmostEqual(lines[0].cofins_value, 107.34, places=2)

    def test_import_in_nfe_map_piscofins(self):
        """A non-cumulative buyer books its own PIS/COFINS credit
        (1,65% / 7,6% with the incoming CST) on the base of the file,
        not the rates of a cumulative supplier (0,65% / 3%)."""
        self._set_non_cumulative_company(map_piscofins=True)
        move = self._import_piscofins_move(self._piscofins_file_content())

        lines = move.invoice_line_ids
        self.assertEqual(
            lines.mapped("pis_tax_id"), self.env.ref("l10n_br_fiscal.tax_pis_1_65")
        )
        self.assertEqual(
            lines.mapped("cofins_tax_id"),
            self.env.ref("l10n_br_fiscal.tax_cofins_7_6"),
        )
        self.assertEqual(lines.mapped("pis_cst_id.code"), ["50"])
        self.assertEqual(lines.mapped("cofins_cst_id.code"), ["50"])
        self.assertEqual(set(lines.mapped("pis_percent")), {1.65})
        self.assertEqual(set(lines.mapped("cofins_percent")), {7.6})
        self.assertEqual(tuple(lines.mapped("pis_base")), self.PISCOFINS_BASES)
        self.assertEqual(tuple(lines.mapped("pis_value")), self.PIS_CREDITS)
        self.assertEqual(tuple(lines.mapped("cofins_value")), self.COFINS_CREDITS)
        for line in lines:
            self.assertIn(line.pis_tax_id, line.fiscal_tax_ids)
            self.assertIn(line.cofins_tax_id, line.fiscal_tax_ids)

        self._assert_payable_is_document_total(move)
        # the line books the credit with the values of the lines (the gap the
        # OCA branch pinned until OCA #5156 does not exist here)
        self.assertAlmostEqual(
            self._booked_tax(move, "l10n_br_fiscal.tax_group_pis"),
            sum(self.PIS_CREDITS),
            places=2,
        )
        self.assertAlmostEqual(
            self._booked_tax(move, "l10n_br_fiscal.tax_group_cofins"),
            sum(self.COFINS_CREDITS),
            places=2,
        )

    def test_import_in_nfe_keep_supplier_piscofins(self):
        """Without the option the rates of the file are kept."""
        self._set_non_cumulative_company(map_piscofins=False)
        move = self._import_piscofins_move(self._piscofins_file_content())
        self._assert_supplier_piscofins(move.invoice_line_ids)
        self._assert_payable_is_document_total(move)

    def test_import_in_nfe_map_piscofins_other_company(self):
        """The option of another company does not apply."""
        self._set_non_cumulative_company(map_piscofins=False)
        self.env.ref("l10n_br_base.empresa_lucro_real").sudo().write(
            {"nfe_import_map_piscofins": True}
        )
        document = self._import_piscofins_document(self._piscofins_file_content())
        self._assert_supplier_piscofins(document.fiscal_line_ids)

    def test_import_in_nfe_map_piscofins_sale_return(self):
        """A sale return is not a purchase: its PIS/COFINS are not mapped."""
        self._set_non_cumulative_company(map_piscofins=True)
        document = self._import_piscofins_document(
            self._piscofins_file_content(),
            operation_xmlid="l10n_br_fiscal.fo_devolucao_venda",
        )
        self._assert_supplier_piscofins(document.fiscal_line_ids)

    def test_import_in_nfe_map_piscofins_monophasic(self):
        """A PIS the supplier did not charge (CST 04, monophasic, no base)
        is not mapped to a credit."""
        self._set_non_cumulative_company(map_piscofins=True)
        document = self._import_piscofins_document(
            self._piscofins_file_content(
                pis_block=b"<PIS><PISNT><CST>04</CST></PISNT></PIS>"
            )
        )
        lines = document.fiscal_line_ids
        self.assertEqual(lines.mapped("pis_cst_id.code"), ["04"])
        self.assertEqual(set(lines.mapped("pis_value")), {0.0})
        # PIS and COFINS are remapped together: the COFINS (CST 01) keeps the
        # file too, and the lines are listed in the document message
        self.assertEqual(
            lines.mapped("cofins_tax_id"), self.env.ref("l10n_br_fiscal.tax_cofins_3")
        )
        self.assertEqual(lines.mapped("cofins_cst_id.code"), ["01"])
        self.assertEqual(lines.mapped("cofins_value"), [107.34, 90.79, 72.64, 45.40])
        self.assertTrue(document.message_ids.filtered("body"))

    def test_import_in_nfe_map_piscofins_other_cst(self):
        """A PIS with another CST (49, other operations of output) is not
        mapped, even with a base."""
        self._set_non_cumulative_company(map_piscofins=True)
        document = self._import_piscofins_document(
            self._piscofins_file_content(
                pis_block=b"<PIS><PISOutr><CST>49</CST><vBC>1000.00</vBC>"
                b"<pPIS>0.6500</pPIS><vPIS>6.50</vPIS></PISOutr></PIS>"
            )
        )
        lines = document.fiscal_line_ids
        self.assertEqual(lines.mapped("pis_cst_id.code"), ["49"])
        self.assertEqual(set(lines.mapped("pis_percent")), {0.65})
        self.assertEqual(set(lines.mapped("pis_value")), {6.50})

    PIS_99_BLOCK = (
        b"<PIS><PISOutr><CST>99</CST><vBC>%s</vBC>"
        b"<pPIS>0.6500</pPIS><vPIS>0.00</vPIS></PISOutr></PIS>"
    )
    COFINS_99_BLOCK = (
        b"<COFINS><COFINSOutr><CST>99</CST><vBC>%s</vBC>"
        b"<pCOFINS>3.0000</pCOFINS><vCOFINS>0.00</vCOFINS></COFINSOutr></COFINS>"
    )

    def test_import_in_nfe_map_piscofins_supplier_cst_99(self):
        """A supplier CST 99 with a base gives the full credit (1,65% /
        7,6%) on that base, as the CST 01 does."""
        self._set_non_cumulative_company(map_piscofins=True)
        document = self._import_piscofins_document(
            self._piscofins_file_content(
                pis_block=self.PIS_99_BLOCK % b"1000.00",
                cofins_block=self.COFINS_99_BLOCK % b"1000.00",
            )
        )
        lines = document.fiscal_line_ids
        self.assertEqual(
            lines.mapped("pis_tax_id"), self.env.ref("l10n_br_fiscal.tax_pis_1_65")
        )
        self.assertEqual(
            lines.mapped("cofins_tax_id"),
            self.env.ref("l10n_br_fiscal.tax_cofins_7_6"),
        )
        self.assertEqual(lines.mapped("pis_cst_id.code"), ["50"])
        self.assertEqual(lines.mapped("cofins_cst_id.code"), ["50"])
        self.assertEqual(set(lines.mapped("pis_base")), {1000.0})
        self.assertEqual(set(lines.mapped("pis_value")), {16.5})
        self.assertEqual(set(lines.mapped("cofins_value")), {76.0})

    def test_import_in_nfe_map_piscofins_supplier_cst_99_without_base(self):
        """A supplier CST 99 declared without base (rate 0, e.g. a note
        without PIS/COFINS) is not remapped: there is no base to credit."""
        self._set_non_cumulative_company(map_piscofins=True)
        document = self._import_piscofins_document(
            self._piscofins_file_content(
                pis_block=self.PIS_99_BLOCK % b"0.00",
                cofins_block=self.COFINS_99_BLOCK % b"0.00",
            )
        )
        lines = document.fiscal_line_ids
        self.assertEqual(lines.mapped("pis_cst_id.code"), ["99"])
        self.assertEqual(lines.mapped("cofins_cst_id.code"), ["99"])
        self.assertEqual(set(lines.mapped("pis_value")), {0.0})
        self.assertEqual(set(lines.mapped("cofins_value")), {0.0})

    def test_import_in_nfe_map_piscofins_own_use_takes_no_credit(self):
        """A line of use and consumption (CFOP 1556) takes no credit: what
        the supplier declared (CST 01 or 99) is dropped, the other lines of
        the note are still remapped."""
        self._set_non_cumulative_company(map_piscofins=False)
        document = self._import_piscofins_document(self._piscofins_file_content())
        fuel, other = document.fiscal_line_ids[:2]
        self.assertTrue(fuel.pis_value and fuel.cofins_value)
        fuel.cfop_id = self.env.ref("l10n_br_fiscal.cfop_1556")
        self.company.sudo().nfe_import_map_piscofins = True
        notes = document.fiscal_line_ids._import_review_piscofins(
            map_piscofins=True, company=self.company
        )
        for line in fuel:
            self.assertFalse(line.pis_tax_id | line.cofins_tax_id)
            self.assertEqual(line.pis_cst_id.code, "70")
            self.assertEqual(line.cofins_cst_id.code, "70")
            self.assertEqual((line.pis_value, line.cofins_value), (0.0, 0.0))
            self.assertEqual((line.pis_base, line.cofins_base), (0.0, 0.0))
        self.assertTrue(any(fuel.name in note for note in notes))
        self.assertEqual(other.pis_cst_id.code, "50")
        self.assertEqual(other.pis_tax_id, self.env.ref("l10n_br_fiscal.tax_pis_1_65"))
        self.assertEqual(other.pis_value, 49.94)

    def _own_use_product(self):
        """The product of the first line of the file (cProd 1070147) is
        registered as material of use and consumption (fiscal type 07)."""
        return self.env["product.product"].create(
            {"name": "Own use material", "default_code": "1070147", "fiscal_type": "07"}
        )

    def _assert_no_piscofins_credit(self, line):
        self.assertFalse(line.pis_tax_id | line.cofins_tax_id)
        self.assertEqual(line.pis_cst_id.code, "70")
        self.assertEqual(line.cofins_cst_id.code, "70")
        self.assertEqual((line.pis_value, line.cofins_value), (0.0, 0.0))
        self.assertEqual((line.pis_base, line.cofins_base), (0.0, 0.0))

    def test_import_in_nfe_map_piscofins_own_use_product(self):
        """Imported as is, without touching the lines: the supplier declares
        the sale CFOP 6101 with PIS/COFINS CST 01 and the operation line comes
        from that CFOP, but the product is of use and consumption, so the
        line takes no credit."""
        self._set_non_cumulative_company(map_piscofins=True)
        product = self._own_use_product()
        document = self._import_piscofins_document(self._piscofins_file_content())
        own_use, other = document.fiscal_line_ids[:2]
        self.assertEqual(own_use.product_id, product)
        self.assertEqual(own_use.partner_cfop_id.code, "6101")
        self._assert_no_piscofins_credit(own_use)
        self.assertEqual(other.pis_cst_id.code, "50")
        self.assertEqual(other.pis_value, 49.94)

    def test_import_in_nfe_map_piscofins_own_use_cst_99_without_value(self):
        """A supplier CST 99 with a base but no value on a line of use and
        consumption does not become a credit (CST 50): it gets the CST 70."""
        self._set_non_cumulative_company(map_piscofins=True)
        self._own_use_product()
        document = self._import_piscofins_document(
            self._piscofins_file_content(
                pis_block=self.PIS_99_BLOCK % b"1000.00",
                cofins_block=self.COFINS_99_BLOCK % b"1000.00",
            )
        )
        own_use, other = document.fiscal_line_ids[:2]
        self._assert_no_piscofins_credit(own_use)
        self.assertEqual(other.pis_cst_id.code, "50")
        self.assertEqual(other.pis_value, 16.5)

    def test_import_in_nfe_map_piscofins_base_without_rate(self):
        """A supplier that declares a base but neither rate nor value (a
        Simples supplier, CST 99 with vBC and pPIS 0) is not remapped to the
        full credit: the line keeps the file."""
        self._set_non_cumulative_company(map_piscofins=True)
        document = self._import_piscofins_document(
            self._piscofins_file_content(
                pis_block=b"<PIS><PISOutr><CST>99</CST><vBC>1000.00</vBC>"
                b"<pPIS>0.0000</pPIS><vPIS>0.00</vPIS></PISOutr></PIS>",
                cofins_block=b"<COFINS><COFINSOutr><CST>99</CST><vBC>1000.00</vBC>"
                b"<pCOFINS>0.0000</pCOFINS><vCOFINS>0.00</vCOFINS>"
                b"</COFINSOutr></COFINS>",
            )
        )
        lines = document.fiscal_line_ids
        self.assertEqual(lines.mapped("pis_cst_id.code"), ["99"])
        self.assertEqual(lines.mapped("cofins_cst_id.code"), ["99"])
        self.assertNotIn(
            self.env.ref("l10n_br_fiscal.tax_pis_1_65"), lines.mapped("pis_tax_id")
        )
        self.assertEqual(set(lines.mapped("pis_value")), {0.0})
        self.assertEqual(set(lines.mapped("cofins_value")), {0.0})

    def test_import_in_nfe_map_piscofins_without_base(self):
        """A taxed PIS (CST 01) declared without base keeps the file."""
        self._set_non_cumulative_company(map_piscofins=True)
        document = self._import_piscofins_document(
            self._piscofins_file_content(
                pis_block=b"<PIS><PISAliq><CST>01</CST><vBC>0.00</vBC>"
                b"<pPIS>0.6500</pPIS><vPIS>0.00</vPIS></PISAliq></PIS>"
            )
        )
        lines = document.fiscal_line_ids
        self.assertEqual(
            lines.mapped("pis_tax_id"), self.env.ref("l10n_br_fiscal.tax_pis_0_65")
        )
        self.assertEqual(lines.mapped("pis_cst_id.code"), ["01"])
        self.assertEqual(set(lines.mapped("pis_value")), {0.0})

    def test_import_in_nfe_unknown_pis_rate(self):
        """A PIS rate without any fiscal tax leaves no value without a tax:
        the amount payable stays the total of the document and the declared
        value is noted on the fiscal document."""
        self._set_non_cumulative_company(map_piscofins=False)
        move = self._import_piscofins_move(
            self._piscofins_file_content(supplier_pis_rate=b"3.0000")
        )
        lines = move.invoice_line_ids
        self.assertFalse(lines.mapped("pis_tax_id"))
        self.assertEqual(set(lines.mapped("pis_value")), {0.0})
        self.assertEqual(set(lines.mapped("pis_percent")), {3.0})
        self.assertEqual(tuple(lines.mapped("pis_base")), self.PISCOFINS_BASES)
        self._assert_payable_is_document_total(move)
        notes = "".join(move.fiscal_document_id.message_ids.mapped("body"))
        # structure only, the text is translatable: the message exists and
        # lists each declared value
        self.assertTrue(notes)
        for value in ("23.26", "19.67", "15.74", "9.84"):
            self.assertIn(value, notes)

    def test_import_in_nfe_unknown_pis_rate_mapped(self):
        """With the option, a PIS rate without any fiscal tax is replaced
        by the mapped one."""
        self._set_non_cumulative_company(map_piscofins=True)
        move = self._import_piscofins_move(
            self._piscofins_file_content(supplier_pis_rate=b"3.0000")
        )
        lines = move.invoice_line_ids
        self.assertEqual(
            lines.mapped("pis_tax_id"), self.env.ref("l10n_br_fiscal.tax_pis_1_65")
        )
        self.assertEqual(tuple(lines.mapped("pis_value")), self.PIS_CREDITS)
        self._assert_payable_is_document_total(move)

    def test_import_in_nfe_map_piscofins_only_one_mapped(self):
        """If only one of PIS and COFINS can be mapped, none is remapped: both
        keep the file and the lines are listed in the document message."""
        self._set_non_cumulative_company(map_piscofins=True)
        original = NFeLine._import_mapped_piscofins_vals

        def _no_pis(line, kind, tax):
            if kind == "pis":
                return {}
            return original(line, kind, tax)

        with patch.object(NFeLine, "_import_mapped_piscofins_vals", _no_pis):
            document = self._import_piscofins_document(self._piscofins_file_content())
        self._assert_supplier_piscofins(document.fiscal_line_ids)
        self.assertEqual(
            document.fiscal_line_ids.mapped("cofins_tax_id"),
            self.env.ref("l10n_br_fiscal.tax_cofins_3"),
        )
        notes = "".join(document.message_ids.mapped("body"))
        for line in document.fiscal_line_ids:
            self.assertIn(line.name, notes)

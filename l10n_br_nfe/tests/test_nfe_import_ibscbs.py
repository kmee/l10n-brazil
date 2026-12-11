# Copyright 2026 KMEE INFORMATICA LTDA
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import base64
import os
from decimal import ROUND_HALF_UP, Decimal
from unittest import SkipTest

from lxml import etree

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import Form, TransactionCase, tagged

from odoo.addons import l10n_br_nfe

NFE_NS = "http://www.portalfiscal.inf.br/nfe"
NS = {"n": NFE_NS}


def _q2(value):
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@tagged("post_install", "-at_install")
class NFeImportIbsCbsTest(TransactionCase):
    """IBS/CBS of an incoming NF-e (supplier XML) imported into a vendor bill.

    The synthetic file is the 4 lines test NF-e (vNF 12.108,10, three
    installments that add up to the same amount) with an IBSCBS group added
    to each item. Needs l10n_br_account: skipped when it is not installed.
    """

    VNF = 12108.10

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not cls.env["ir.module.module"].search_count(
            [("name", "=", "l10n_br_account"), ("state", "=", "installed")]
        ):
            raise SkipTest("l10n_br_account is not installed")
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.user = cls.env["res.users"].create(
            {
                "name": "Because I am accountman!",
                "login": "accountman_ibscbs",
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
        cls.user.partner_id.email = "accountman_ibscbs@test.com"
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
        # IBS of 2027: 0,05% state + 0,05% municipal; and the same with a
        # 60% rate reduction (cClassTrib 200034)
        cls.ibs_2027 = cls._create_ibs_tax("IBS 0,05% UF + 0,05% Mun", 0.10, 0.05)
        cls.ibs_2027_red_60 = cls._create_ibs_tax(
            "IBS 0,05% UF + 0,05% Mun red 60", 0.10, 0.05, percent_reduction=60.0
        )
        cls.cbs_2027 = cls._create_cbs_tax("CBS 10,4%", 10.40)

    @classmethod
    def _create_ibs_tax(cls, name, percent, mun_percent, percent_reduction=0.0):
        return (
            cls.env["l10n_br_fiscal.tax"]
            .sudo()
            .create(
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
        )

    @classmethod
    def _create_cbs_tax(cls, name, percent, percent_reduction=0.0):
        return (
            cls.env["l10n_br_fiscal.tax"]
            .sudo()
            .create(
                {
                    "name": name,
                    "tax_group_id": cls.env.ref("l10n_br_fiscal.tax_group_cbs").id,
                    "percent_amount": percent,
                    "percent_reduction": percent_reduction,
                    "percent_debit_credit": 0.0,
                    "value_amount": 0.0,
                    "icmsst_mva_percent": 0.0,
                    "icmsst_value": 0.0,
                    "cst_in_id": cls.env.ref("l10n_br_fiscal.cst_cbs_000").id,
                    "cst_out_id": cls.env.ref("l10n_br_fiscal.cst_cbs_000").id,
                }
            )
        )

    # ------------------------------------------------------------ the file

    def _ibscbs_xml(self, cst, cclass, p_uf, p_mun, p_cbs, red=None, vbc=None):
        """The IBSCBS group of an item: the values are the ones a supplier
        would state (rate, optional gRed, value on the item base)."""
        red = Decimal(red or 0)

        def part(tag_p, tag_v, rate):
            eff = Decimal(rate) * (100 - red) / 100
            gred = ""
            if red:
                gred = (
                    f"<gRed><pRedAliq>{red.quantize(Decimal('0.0001'))}</pRedAliq>"
                    f"<pAliqEfet>{eff.quantize(Decimal('0.0001'))}</pAliqEfet></gRed>"
                )
            value = _q2(vbc * eff / 100)
            nominal = Decimal(rate).quantize(Decimal("0.0001"))
            return (
                value,
                f"<{tag_p}>{nominal}</{tag_p}>{gred}<{tag_v}>{value}</{tag_v}>",
            )

        v_uf, x_uf = part("pIBSUF", "vIBSUF", p_uf)
        v_mun, x_mun = part("pIBSMun", "vIBSMun", p_mun)
        v_cbs, x_cbs = part("pCBS", "vCBS", p_cbs)
        xml = (
            f"<IBSCBS xmlns='{NFE_NS}'><CST>{cst}</CST><cClassTrib>{cclass}"
            f"</cClassTrib><gIBSCBS><vBC>{vbc}</vBC><gIBSUF>{x_uf}</gIBSUF>"
            f"<gIBSMun>{x_mun}</gIBSMun><vIBS>{v_uf + v_mun}</vIBS>"
            f"<gCBS>{x_cbs}</gCBS></gIBSCBS></IBSCBS>"
        )
        return etree.fromstring(xml), (v_uf, v_mun, v_cbs)

    def _file_content(
        self,
        cst="000",
        cclass="000001",
        rates=("0.05", "0.05", "10.40"),
        red=None,
        selective_tax=False,
    ):
        file_path = os.path.join(
            l10n_br_nfe.__path__[0],
            "tests",
            "nfe",
            "35231149647316000169550010000661061151600085-nfe.xml",
        )
        tree = etree.parse(file_path)
        # the document key of the base file is from 2023-11: posting the bill
        # opens the document and the date must agree with the key
        for emission in tree.xpath("//n:ide/n:dhEmi", namespaces=NS):
            emission.text = "2023-11-09T13:47:12-03:00"
        self.expected = {"ibs_uf": [], "ibs_mun": [], "cbs": []}
        for det in tree.xpath("//n:det", namespaces=NS):
            vprod = Decimal(det.xpath("n:prod/n:vProd", namespaces=NS)[0].text)
            group, values = self._ibscbs_xml(cst, cclass, *rates, red=red, vbc=vprod)
            for key, value in zip(("ibs_uf", "ibs_mun", "cbs"), values, strict=True):
                self.expected[key].append(float(value))
            imposto = det.xpath("n:imposto", namespaces=NS)[0]
            # the file already has the 2026 group (IBS 0,10%, CBS 0,90%)
            for old in imposto.xpath("n:IBSCBS", namespaces=NS):
                imposto.remove(old)
            if selective_tax:
                imposto.append(
                    etree.fromstring(
                        f"<IS xmlns='{NFE_NS}'><CSTIS>000</CSTIS>"
                        f"<cClassTribIS>000001</cClassTribIS><vBCIS>{vprod}</vBCIS>"
                        f"<pIS>1.0000</pIS><vIS>{_q2(vprod / 100)}</vIS></IS>"
                    )
                )
            imposto.append(group)
        if selective_tax:
            ibscbs_total = tree.xpath("//n:total/n:IBSCBSTot", namespaces=NS)[0]
            ibscbs_total.addprevious(
                etree.fromstring(f"<ISTot xmlns='{NFE_NS}'><vIS>119.76</vIS></ISTot>")
            )
        return etree.tostring(tree, xml_declaration=True, encoding="UTF-8")

    def _import_wizard(self, file_content):
        wizard = self.env["l10n_br_fiscal.document.import.wizard"].create({})
        with Form(wizard) as import_form:
            import_form.file = base64.b64encode(file_content)
            import_form.fiscal_operation_id = self.env.ref("l10n_br_fiscal.fo_compras")
        return wizard

    def _import_move(self, file_content):
        action = self._import_wizard(file_content).action_import_and_open_move()
        return self.env["account.move"].browse(action["res_id"])

    def _payable(self, move):
        return sum(
            move.line_ids.filtered(
                lambda line: line.display_type == "payment_term"
            ).mapped("credit")
        )

    def _booked_tax(self, move, tax_group_xmlid):
        fiscal_group = self.env.ref(tax_group_xmlid)
        return sum(
            move.line_ids.filtered(
                lambda line: line.tax_line_id.tax_group_id.fiscal_tax_group_id
                == fiscal_group
            ).mapped("balance")
        )

    def _assert_payable_is_document_total(self, move):
        self.assertAlmostEqual(self._payable(move), self.VNF, places=2)
        self.assertAlmostEqual(move.amount_total, self.VNF, places=2)

    # --------------------------------------------------------------- tests

    def test_import_reads_cclasstrib_and_gred(self):
        """cClassTrib 200034 and its gRed (60%) of the file are kept: the line
        is not remapped to the operation classification (000001), the
        reduction is read and the credit is booked as declared."""
        move = self._import_move(
            self._file_content(
                cst="200",
                cclass="200034",
                rates=("0.05", "0.05", "0.90"),
                red="60",
            )
        )
        lines = move.invoice_line_ids
        self.assertEqual(set(lines.mapped("tax_classification_id.code")), {"200034"})
        self.assertEqual(set(lines.mapped("ibs_reduction")), {60.0})
        self.assertEqual(set(lines.mapped("cbs_reduction")), {60.0})
        self.assertEqual(lines.mapped("ibs_tax_id"), self.ibs_2027_red_60)
        self.assertEqual(
            lines.mapped("cbs_tax_id"),
            self.env.ref("l10n_br_fiscal.tax_cbs_0_9_red_60"),
        )
        self.assertEqual(set(lines.mapped("ibs_mun_percent")), {0.05})
        self.assertEqual(
            [
                round(a + b, 2)
                for a, b in zip(
                    self.expected["ibs_uf"], self.expected["ibs_mun"], strict=True
                )
            ],
            lines.mapped("ibs_value"),
        )
        self.assertEqual(self.expected["cbs"], lines.mapped("cbs_value"))
        self._assert_payable_is_document_total(move)
        self.assertAlmostEqual(
            self._booked_tax(move, "l10n_br_fiscal.tax_group_cbs"),
            sum(self.expected["cbs"]),
            places=2,
        )

    def test_import_without_gred_keeps_000001(self):
        """No gRed: reduction 0, the full rate taxes and the credit booked;
        the payable is the document total."""
        move = self._import_move(self._file_content())
        lines = move.invoice_line_ids
        self.assertEqual(set(lines.mapped("tax_classification_id.code")), {"000001"})
        self.assertEqual(set(lines.mapped("ibs_reduction")), {0.0})
        self.assertEqual(lines.mapped("ibs_tax_id"), self.ibs_2027)
        self.assertEqual(lines.mapped("cbs_tax_id"), self.cbs_2027)
        self._assert_payable_is_document_total(move)
        self.assertAlmostEqual(
            self._booked_tax(move, "l10n_br_fiscal.tax_group_cbs"),
            sum(self.expected["cbs"]),
            places=2,
        )
        self.assertAlmostEqual(
            self._booked_tax(move, "l10n_br_fiscal.tax_group_ibs"),
            sum(self.expected["ibs_uf"]) + sum(self.expected["ibs_mun"]),
            places=2,
        )

    def test_import_other_ibs_split_keeps_the_credit(self):
        """The same total IBS rate with another state/municipal split (0,07 +
        0,03 instead of 0,05 + 0,05) is linked to the tax of that rate and the
        split of the file stays on the line: the credit is not lost."""
        move = self._import_move(self._file_content(rates=("0.07", "0.03", "10.40")))
        lines = move.invoice_line_ids
        self.assertTrue(all(lines.mapped("ibs_tax_id")))
        self.assertEqual(set(lines.mapped("ibs_mun_percent")), {0.03})
        self.assertEqual(lines.mapped("ibs_mun_value"), self.expected["ibs_mun"])
        self._assert_payable_is_document_total(move)
        self.assertAlmostEqual(
            self._booked_tax(move, "l10n_br_fiscal.tax_group_ibs"),
            sum(self.expected["ibs_uf"]) + sum(self.expected["ibs_mun"]),
            places=2,
        )

    def test_import_unmatched_cbs_blocks_confirmation(self):
        """A CBS rate with no fiscal tax (9,20%) is not dropped silently: the
        document is flagged, the payable is not reduced and neither the
        document nor the bill can be confirmed until a tax is set."""
        move = self._import_move(self._file_content(rates=("0.05", "0.05", "9.20")))
        document = move.fiscal_document_id
        lines = document.fiscal_line_ids
        self.assertFalse(any(lines.mapped("cbs_tax_id")))
        self.assertEqual(lines.mapped("cbs_value"), self.expected["cbs"])
        # IBS is matched, so only the CBS is reported
        self.assertEqual(
            [names for _line, names in document._get_unmatched_imported_ibscbs()],
            [["CBS"]] * 4,
        )
        self.assertTrue(
            any("CBS" in (m.body or "") for m in document.message_ids),
            "the import must leave a note about the unmatched CBS",
        )
        self._assert_payable_is_document_total(move)
        with self.assertRaisesRegex(UserError, "CBS"):
            document.action_document_confirm()
        with self.assertRaisesRegex(UserError, "CBS"):
            move.action_post()
        self.assertEqual(move.state, "draft")

        # the user registers the tax and sets it on the lines: nothing blocks
        lines.write({"cbs_tax_id": self._create_cbs_tax("CBS 9,2%", 9.20).id})
        document._check_imported_ibscbs_taxes()

    def _unmatched_cbs_move(self):
        move = self._import_move(self._file_content(rates=("0.05", "0.05", "9.20")))
        self.assertFalse(any(move.fiscal_document_id.fiscal_line_ids.mapped("cbs_tax_id")))
        return move

    def _assert_cbs_credit_booked(self, move):
        """After the tax is set the bill posts, books the CBS credit as
        declared in the file and the payable is still the document total."""
        move.action_post()
        self.assertEqual(move.state, "posted")
        self.assertAlmostEqual(
            self._booked_tax(move, "l10n_br_fiscal.tax_group_cbs"),
            sum(self.expected["cbs"]),
            places=2,
        )
        self._assert_payable_is_document_total(move)

    def test_import_unmatched_cbs_set_on_fiscal_lines_then_post(self):
        """Way out of the block 1: tax set on the lines of the fiscal
        document, then the bill posts with the credit booked."""
        move = self._unmatched_cbs_move()
        tax = self._create_cbs_tax("CBS 9,2%", 9.20)
        move.fiscal_document_id.fiscal_line_ids.write({"cbs_tax_id": tax.id})
        self._assert_cbs_credit_booked(move)

    def test_import_unmatched_cbs_set_on_move_lines_then_post(self):
        """Way out of the block 2: tax set on the invoice lines (write)."""
        move = self._unmatched_cbs_move()
        tax = self._create_cbs_tax("CBS 9,2%", 9.20)
        move.invoice_line_ids.write({"cbs_tax_id": tax.id})
        self._assert_cbs_credit_booked(move)

    def test_import_unmatched_cbs_set_in_the_bill_form_then_post(self):
        """Way out of the block 3: the user edits the lines in the bill form."""
        move = self._unmatched_cbs_move()
        tax = self._create_cbs_tax("CBS 9,2%", 9.20)
        with Form(move) as bill:
            for index in range(len(move.invoice_line_ids)):
                with bill.invoice_line_ids.edit(index) as line:
                    line.cbs_tax_id = tax
        self._assert_cbs_credit_booked(move)

    def test_import_unmatched_ibs_reduction_blocks_confirmation(self):
        """The reduction counts in the match: a gRed of 45% has no tax, it is
        reported instead of linking the tax of another reduction."""
        move = self._import_move(
            self._file_content(
                cst="200",
                cclass="200034",
                rates=("0.05", "0.05", "0.90"),
                red="45",
            )
        )
        lines = move.fiscal_document_id.fiscal_line_ids
        self.assertEqual(set(lines.mapped("ibs_reduction")), {45.0})
        self.assertFalse(any(lines.mapped("ibs_tax_id")))
        with self.assertRaisesRegex(UserError, "IBS"):
            move.fiscal_document_id.action_document_confirm()

    def test_import_with_selective_tax_group(self):
        """A file with the Imposto Seletivo group (IS/ISTot) imports."""
        move = self._import_move(self._file_content(selective_tax=True))
        self.assertEqual(len(move.invoice_line_ids), 4)
        self._assert_payable_is_document_total(move)
